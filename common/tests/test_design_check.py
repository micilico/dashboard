from __future__ import annotations

from pathlib import Path

import pytest

from scripts.design_check import RULES, main, scan

TOKENS = "common/css/tokens.css"
BASE = "common/css/base.css"


def _write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _only(root: Path, rule: str) -> list[str]:
    return [violation.snippet for violation in scan(root, rules=[rule])]


def test_hex_outside_tokens_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, TOKENS, ":root { --bg: #07080b; }")
    _write(tmp_path, BASE, ".card { background: #101217; color: rgba(0, 0, 0, 0.5); }")

    violations = scan(tmp_path, rules=["colors"])

    assert len(violations) == 1
    assert violations[0].path == tmp_path / BASE
    assert violations[0].line == 1
    assert violations[0].rule == "colors"


def test_hex_allowed_in_tokens_only(tmp_path: Path) -> None:
    _write(tmp_path, TOKENS, ":root { --bg: #07080b; --accent: #7c6cff; }")

    assert scan(tmp_path, rules=["colors"]) == []


def test_hex_in_selector_or_url_is_not_a_color(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        "#abc:hover { fill: url(#abc); }\n.icon { fill: url(#fade); }\n",
    )

    assert scan(tmp_path, rules=["colors"]) == []


def test_hex_inside_string_is_not_a_color(tmp_path: Path) -> None:
    _write(tmp_path, BASE, '.badge::before { content: "#fff"; }\n')

    assert scan(tmp_path, rules=["colors"]) == []


def test_font_size_literal_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".title { font-size: 16px; }\n")

    violations = scan(tmp_path, rules=["typography"])

    assert [violation.rule for violation in violations] == ["typography"]
    assert violations[0].line == 1


def test_font_size_token_and_clamp_are_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        ".title { font-size: var(--fs-lg); }\n"
        ".hero { font-size: clamp(2rem, 5vw, var(--fs-4xl)); }\n"
        ".quiet { font-size: inherit; }\n",
    )

    assert scan(tmp_path, rules=["typography"]) == []


def test_font_size_literal_allowed_in_tokens(tmp_path: Path) -> None:
    _write(tmp_path, TOKENS, ":root { --fs-lg: 16px; }")

    assert scan(tmp_path, rules=["typography"]) == []


def test_border_radius_px_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".card { border-radius: 12px; }\n")

    violations = scan(tmp_path, rules=["radius"])

    assert len(violations) == 1
    assert violations[0].rule == "radius"


def test_border_radius_tokens_and_percent_are_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        ".card { border-radius: var(--radius-control); }\n"
        ".dot { border-radius: 50%; }\n"
        ".flat { border-radius: 0; }\n",
    )

    assert scan(tmp_path, rules=["radius"]) == []


def test_border_radius_pill_requires_opt_in(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".pill { border-radius: 999px; }\n")

    assert len(scan(tmp_path, rules=["radius"])) == 1
    assert scan(tmp_path, rules=["radius"], allow_pill=True) == []


def test_padding_px_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".card { padding: 24px; }\n")

    violations = scan(tmp_path, rules=["spacing"])

    assert len(violations) == 1
    assert violations[0].snippet == "padding: 24px"


def test_padding_token_is_allowed(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".card { padding: var(--space-24); }\n")

    assert scan(tmp_path, rules=["spacing"]) == []


def test_mixed_component_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, BASE, ".card { padding: 24px auto; }\n")

    violations = scan(tmp_path, rules=["spacing"])

    assert len(violations) == 1
    assert "24px" in violations[0].snippet


def test_non_token_spacing_values_are_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        ".a { margin: 0 auto; }\n"
        ".b { padding: 0.5rem 1.25em; }\n"
        ".c { gap: 2%; }\n"
        ".d { padding: calc(var(--space-4) + 2px); }\n"
        ".e { padding: 1px 2px 0; }\n"
        ".f { padding: 100px; }\n",
    )

    assert scan(tmp_path, rules=["spacing"]) == []


def test_media_query_declarations_are_scanned(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        "@media (max-width: 720px) {\n  .card { padding: 16px; }\n}\n",
    )

    violations = scan(tmp_path, rules=["spacing"])

    assert len(violations) == 1
    assert violations[0].line == 2


def test_allow_marker_suppresses_only_its_line(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        ".a { padding: 24px; } /* design-check: allow */\n"
        ".b { padding: 24px; }\n",
    )

    violations = scan(tmp_path, rules=["spacing"])

    assert len(violations) == 1
    assert violations[0].line == 2


def test_allow_marker_does_not_silence_other_rules(tmp_path: Path) -> None:
    _write(
        tmp_path,
        BASE,
        ".a { color: #fff; padding: 24px; } /* design-check: allow */\n",
    )

    violations = scan(tmp_path)

    assert [violation.rule for violation in violations] == ["colors"]


def test_dist_and_other_roots_are_excluded(tmp_path: Path) -> None:
    _write(tmp_path, "common/css/dist/bundle.css", ".x { color: #fff; }\n")
    _write(tmp_path, "torrent-panel/torrent_panel/static/app.css", ".x { color: #fff; }\n")
    _write(tmp_path, "docs/extra.css", ".x { color: #fff; }\n")

    violations = scan(tmp_path, rules=["colors"])

    assert len(violations) == 1
    assert violations[0].path.name == "app.css"


def test_scan_rejects_unknown_rule(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        scan(tmp_path, rules=["typo"])


def test_cli_exit_codes_and_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, BASE, ".card { padding: 24px; }\n")

    assert main(["--root", str(tmp_path), "--format", "summary"]) == 1
    captured = capsys.readouterr()
    assert "spacing" in captured.out
    assert "total" in captured.out

    _write(tmp_path, BASE, ".card { padding: var(--space-24); }\n")
    assert main(["--root", str(tmp_path), "--format", "summary"]) == 0


def test_rules_constant_covers_documented_rules() -> None:
    assert RULES == ("colors", "typography", "radius", "spacing")
