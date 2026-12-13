#!/usr/bin/env python3
"""Garde-fou de conformité design pour les CSS du Dashboard.

Le script scanne uniquement les CSS *sources* (jamais les bundles ``/dist/``)
et signale les valeurs qui court-circuitent les tokens de ``common/css/tokens.css``.
Il est volontairement stdlib-only (``re``, ``pathlib``) et n'exécute aucun
sous-processus.

Fichiers scannés
----------------
Récursivement, tous les ``*.css`` sous :

* ``common/css/``
* ``torrent-panel/torrent_panel/static/``
* ``cloud-panel/cloud_panel/static/``
* ``prowlarr-panel/prowlarr_panel/static/``

Tout chemin contenant un dossier ``dist`` est exclu, ainsi que
``common/css/tokens.css`` pour les quatre règles (c'est la source de vérité :
les littéraux y sont légitimes).

Règles
------
1. ``colors`` — aucune valeur hexadécimale (``#rgb``, ``#rgba``, ``#rrggbb``,
   ``#rrggbbaa``) hors de ``tokens.css``. Les couleurs doivent passer par
   ``var(--bg)``, ``var(--text)``, etc. Aucune whitelist de fichier : toute
   occurrence est une violation.
2. ``typography`` — ``font-size`` doit valoir ``var(--fs-*)`` ou un
   ``clamp(...)`` contenant ``var(--fs-*)``. Les mots-clés CSS-wide
   (``inherit``, ``initial``, ``unset``, ``revert``) sont tolérés car ils ne
   figent aucune taille. Les définitions littérales de ``tokens.css`` sont
   hors périmètre.
3. ``radius`` — ``border-radius`` (et ses formes par coin / logiques) ne doit
   pas contenir de longueur ``px`` littérale, sauf ``0px``. ``50%``,
   ``var(--radius-*)`` et les autres unités sont acceptés. ``999px`` (pill)
   est une violation par défaut ; ``--allow-pill`` l'autorise explicitement
   pour les équipes qui l'acceptent.
4. ``spacing`` — ``padding``, ``margin``, ``gap`` (et toutes leurs formes
   ``*-top``, ``*-inline``, ``row-gap``…) ne doivent pas contenir de
   composante ``Npx`` où ``N`` est un multiple de 4 tel que
   ``4 <= N <= 96`` (donc pas ``0``, ``1px``, ``2px``). Une valeur mixte
   comme ``padding: 24px auto`` est signalée pour sa composante ``24px``.
   ``var()``, ``calc()``, ``clamp()``, ``auto``, ``0``, les pourcentages et
   les unités relatives (``em``, ``rem``, ``fr``…) sont acceptés. Les
   déclarations situées dans des ``@media`` sont scannées comme les autres.

Procédure de correction
-----------------------
Typographie (px → token) ::

    10px → var(--fs-3xs)      11px → var(--fs-2xs)
    12px → var(--fs-xs)       13px → var(--fs-sm)
    14px → var(--fs-md)       15px → var(--fs-md)
    16px → var(--fs-lg)       18px → var(--fs-xl)
    20px → var(--fs-2xl)      22px → var(--fs-2xl)
    24px → var(--fs-3xl)

Espacement: ``Npx`` → ``var(--space-N)`` avec
``N ∈ {4, 8, 12, 16, 24, 32, 48, 64, 96}``.

Rayons::

    12px → var(--radius-control)
    18px → var(--radius-panel)
    24px → var(--radius-card)
    32px → var(--radius-hero)

Couleurs: remplacer le littéral par le token sémantique correspondant, ou
l'ajouter dans ``common/css/tokens.css`` s'il manque réellement.

Dérogation ``spacing``
----------------------
Un commentaire ``/* design-check: allow */`` en fin de ligne désactive la
règle ``spacing`` pour cette ligne uniquement. Placé seul sur sa propre ligne
(commentaire d'en-tête), il désactive ``spacing`` pour tout le fichier.
Les règles ``colors``, ``typography`` et ``radius`` ne sont jamais dérogeables.

Utilisation
-----------
::

    .venv/bin/python scripts/design_check.py
    .venv/bin/python scripts/design_check.py --format summary
    .venv/bin/python scripts/design_check.py --rule spacing
    .venv/bin/python scripts/design_check.py --root /chemin/vers/repo

Sortie ``fichier:ligne: règle: extrait`` triée, code de sortie ``1`` si au
moins une violation, ``0`` sinon.
"""

from __future__ import annotations

import argparse
import bisect
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence

LOGGER = logging.getLogger("design_check")

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

CSS_ROOTS: tuple[str, ...] = (
    "common/css",
    "torrent-panel/torrent_panel/static",
    "cloud-panel/cloud_panel/static",
    "prowlarr-panel/prowlarr_panel/static",
)

TOKENS_FILE = "common/css/tokens.css"
RULES: tuple[str, ...] = ("colors", "typography", "radius", "spacing")
RULE_ORDER = {rule: index for index, rule in enumerate(RULES)}

# Commentaires : on les remplace par des espaces en conservant les sauts de
# ligne, afin que les offsets (donc les numéros de ligne) restent exacts.
COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
ALLOW_MARKER_RE = re.compile(r"/\*\s*design-check:\s*allow\s*\*/", re.IGNORECASE)
DECLARATION_RE = re.compile(r"(?P<prop>--[A-Za-z][-\w]*|-?[A-Za-z][-\w]*)\s*:\s*(?P<value>[^;{}]*)")
HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b")
PX_RE = re.compile(r"(?<![\w.])(?P<number>\d+(?:\.\d+)?)px\b", re.IGNORECASE)
PILL_PX = 999

TYPOGRAPHY_OK = {"inherit", "initial", "unset", "revert", "revert-layer"}
RADIUS_PROPERTIES = {
    "border-radius",
    "border-top-left-radius",
    "border-top-right-radius",
    "border-bottom-left-radius",
    "border-bottom-right-radius",
    "border-start-start-radius",
    "border-start-end-radius",
    "border-end-start-radius",
    "border-end-end-radius",
}
SPACING_PROPERTIES = {
    "padding",
    "padding-top",
    "padding-right",
    "padding-bottom",
    "padding-left",
    "padding-inline",
    "padding-inline-start",
    "padding-inline-end",
    "padding-block",
    "padding-block-start",
    "padding-block-end",
    "margin",
    "margin-top",
    "margin-right",
    "margin-bottom",
    "margin-left",
    "margin-inline",
    "margin-inline-start",
    "margin-inline-end",
    "margin-block",
    "margin-block-start",
    "margin-block-end",
    "gap",
    "row-gap",
    "column-gap",
}
FUNCTION_PREFIX_RE = re.compile(
    r"^(?:var|calc|clamp|min|max|env|fit-content|attr)\(",
    re.IGNORECASE,
)
SPACING_KEYWORDS = {"auto", "inherit", "initial", "unset", "revert", "revert-layer", "normal"}


@dataclass(frozen=True)
class Violation:
    """Une valeur non conforme, localisée dans un fichier CSS."""

    path: Path
    line: int
    rule: str
    snippet: str

    def format(self, root: Path) -> str:
        try:
            rel = self.path.relative_to(root)
        except ValueError:
            rel = self.path
        return f"{rel.as_posix()}:{self.line}: {self.rule}: {self.snippet}"


def _strip_comments(text: str) -> str:
    """Remplace chaque commentaire par des espaces en gardant les newlines."""

    def blank(match: re.Match[str]) -> str:
        return "".join("\n" if char == "\n" else " " for char in match.group(0))

    return COMMENT_RE.sub(blank, text)


def _brace_depths(text: str) -> list[int]:
    """Profondeur d'accolade à chaque offset (1 = dans un bloc de déclarations)."""

    depths = [0] * len(text)
    depth = 0
    for index, char in enumerate(text):
        if char == "}":
            depth = max(0, depth - 1)
        depths[index] = depth
        if char == "{":
            depth += 1
    return depths


def _line_starts(text: str) -> list[int]:
    return [index for index, char in enumerate(text) if char == "\n"]


def _line_of(newlines: Sequence[int], offset: int) -> int:
    return bisect.bisect_right(newlines, offset) + 1


def _is_plain_marker(line: str) -> bool:
    remainder = ALLOW_MARKER_RE.sub("", line).strip()
    return not remainder


def _iter_declarations(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Itère ``(start, value_start, prop, value)`` sur les vraies déclarations.

    On ne retient que ce qui se trouve dans un bloc (profondeur >= 1) et
    précédé de ``{`` ou ``;`` : cela écarte les sélecteurs, les préambules
    ``@media`` et les pseudo-URLs comme ``url(http://…)``.
    """

    clean = _strip_comments(text)
    depths = _brace_depths(clean)
    for match in DECLARATION_RE.finditer(clean):
        start = match.start()
        if depths[start] < 1:
            continue
        before = start - 1
        while before >= 0 and clean[before].isspace():
            before -= 1
        if before >= 0 and clean[before] not in "{;":
            continue
        value_start = match.start("value")
        while value_start < len(clean) and clean[value_start].isspace():
            value_start += 1
        yield start, value_start, match.group("prop").lower(), match.group("value").strip()


def _in_string(value: str, offset: int) -> bool:
    quote: str | None = None
    index = 0
    while index < offset:
        char = value[index]
        if char == "\\":
            index += 2
            continue
        if quote is None and char in {"'", '"'}:
            quote = char
        elif quote == char:
            quote = None
        index += 1
    return quote is not None


def _hex_colors(value: str) -> list[str]:
    colors: list[str] = []
    for match in HEX_RE.finditer(value):
        if _in_string(value, match.start()):
            continue
        prefix = value[: match.start()].lower().rstrip()
        if prefix.endswith("url("):
            continue
        colors.append(match.group(0))
    return colors


def _split_components(value: str) -> list[str]:
    """Découpe une valeur sur les espaces de premier niveau (hors parenthèses)."""

    components: list[str] = []
    current: list[str] = []
    depth = 0
    for char in value:
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        if char.isspace() and depth == 0:
            if current:
                components.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        components.append("".join(current))
    return components


def _snippet(prop: str, value: str, limit: int = 140) -> str:
    collapsed = " ".join(f"{prop}: {value}".split())
    if len(collapsed) > limit:
        collapsed = collapsed[: limit - 1] + "…"
    return collapsed


def _typography_ok(value: str) -> bool:
    normalized = value.strip()
    lowered = normalized.lower()
    if lowered in TYPOGRAPHY_OK:
        return True
    if re.fullmatch(r"var\(\s*--fs-[-\w]+\s*\)", normalized, re.IGNORECASE):
        return True
    if lowered.startswith("clamp(") and re.search(r"var\(\s*--fs-[-\w]+", normalized, re.IGNORECASE):
        return True
    return False


def _spacing_component_violates(component: str) -> bool:
    token = component.strip().lower()
    if not token or token in SPACING_KEYWORDS or token == "0":
        return False
    if FUNCTION_PREFIX_RE.match(token):
        return False
    match = re.fullmatch(r"(?P<number>\d+(?:\.\d+)?)px", token)
    if not match:
        return False
    number = float(match.group("number"))
    return number.is_integer() and 4 <= number <= 96 and number % 4 == 0


def _radius_violation(value: str, allow_pill: bool) -> bool:
    for match in PX_RE.finditer(value):
        number = float(match.group("number"))
        if number == 0:
            continue
        if allow_pill and number >= PILL_PX:
            continue
        return True
    return False


def _check_file(
    path: Path,
    *,
    rules: frozenset[str],
    allow_pill: bool,
) -> list[Violation]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:  # pragma: no cover - défensif
        LOGGER.warning("lecture impossible de %s: %s", path, error)
        return []

    newlines = _line_starts(text)
    lines = text.splitlines()
    marker_lines: set[int] = set()
    file_wide_spacing_allow = False
    for match in ALLOW_MARKER_RE.finditer(text):
        line_number = _line_of(newlines, match.start())
        marker_lines.add(line_number)
        line = lines[line_number - 1] if line_number - 1 < len(lines) else ""
        if _is_plain_marker(line):
            file_wide_spacing_allow = True

    violations: list[Violation] = []
    for start, value_start, prop, value in _iter_declarations(text):
        if not value:
            continue
        line_number = _line_of(newlines, value_start)
        declaration_line = _line_of(newlines, start)

        if "colors" in rules:
            colors = _hex_colors(value)
            if colors:
                violations.append(
                    Violation(path, line_number, "colors", _snippet(prop, value))
                )

        if "typography" in rules and prop == "font-size" and not _typography_ok(value):
            violations.append(
                Violation(path, line_number, "typography", _snippet(prop, value))
            )

        if "radius" in rules and prop in RADIUS_PROPERTIES and _radius_violation(value, allow_pill):
            violations.append(
                Violation(path, line_number, "radius", _snippet(prop, value))
            )

        if "spacing" in rules and prop in SPACING_PROPERTIES:
            allowed = file_wide_spacing_allow or bool(
                marker_lines & {line_number, declaration_line}
            )
            if not allowed and any(
                _spacing_component_violates(component)
                for component in _split_components(value)
            ):
                violations.append(
                    Violation(path, line_number, "spacing", _snippet(prop, value))
                )

    return violations


def _css_files(root: Path) -> list[Path]:
    files: set[Path] = set()
    tokens = (root / TOKENS_FILE).resolve()
    for relative in CSS_ROOTS:
        directory = root / relative
        if not directory.is_dir():
            LOGGER.debug("répertoire CSS absent: %s", directory)
            continue
        for path in directory.rglob("*.css"):
            if "dist" in path.parts:
                continue
            if path.resolve() == tokens:
                continue
            if path.is_file():
                files.add(path)
    return sorted(files)


def scan(
    root: Path | str = DEFAULT_ROOT,
    *,
    rules: Iterable[str] | None = None,
    allow_pill: bool = False,
) -> list[Violation]:
    """Scanne ``root`` et renvoie les violations triées.

    ``root`` est injectable (tests) et ``rules`` permet de restreindre aux
    règles voulues.
    """

    root_path = Path(root).resolve()
    selected = frozenset(RULES if rules is None else rules)
    unknown = selected.difference(RULES)
    if unknown:
        raise ValueError(f"règle inconnue: {', '.join(sorted(unknown))}")

    violations: list[Violation] = []
    for path in _css_files(root_path):
        violations.extend(_check_file(path, rules=selected, allow_pill=allow_pill))

    violations.sort(key=lambda item: (item.path.as_posix(), item.line, RULE_ORDER[item.rule]))
    return violations


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="design_check.py",
        description="Vérifie que les CSS sources respectent les tokens design du Dashboard.",
        epilog="Code de sortie 1 si au moins une violation, 0 sinon.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="racine du dépôt à scanner (défaut: parent de scripts/).",
    )
    parser.add_argument(
        "--rule",
        action="append",
        choices=RULES,
        help="limite le contrôle à une règle (répétable).",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("plain", "summary"),
        default="plain",
        help="plain: fichier:ligne par violation ; summary: compteurs par règle.",
    )
    parser.add_argument(
        "--allow-pill",
        action="store_true",
        help="autorise les rayons pill (>= 999px) pour border-radius.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="n'affiche rien, se contente du code de sortie.",
    )
    return parser


def _print_summary(violations: Sequence[Violation], files_count: int) -> None:
    print(f"Design check — {files_count} fichier(s) CSS source scanné(s)")
    counts = {rule: 0 for rule in RULES}
    for violation in violations:
        counts[violation.rule] += 1
    for rule in RULES:
        if counts[rule]:
            print(f"{rule:<12} {counts[rule]:>5}")
    print(f"{'total':<12} {len(violations):>5}")


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    parser = _build_parser()
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"racine introuvable: {root}")

    rules = frozenset(args.rule) if args.rule else frozenset(RULES)
    violations = scan(root, rules=rules, allow_pill=args.allow_pill)

    if not args.quiet:
        try:
            if args.output_format == "summary":
                _print_summary(violations, len(_css_files(root)))
            else:
                for violation in violations:
                    print(violation.format(root))
        except BrokenPipeError:  # pragma: no cover - usage | head
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            return 1 if violations else 0

    return 1 if violations else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
