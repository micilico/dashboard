"""Targeted (selected-directories-only) library inventory.

Mirrors :func:`torrent_panel.services.organizer.build_library_inventory`
anchor resolution, but only ``scandir``\\ s the requested anchor-relative
directories instead of walking the whole mount.  A targeted inventory is
never ``complete``: directories that were not inspected cannot be treated
as known-absent or known-present by callers.
"""

from __future__ import annotations

import os
import posixpath
import time
from collections.abc import Iterable
from typing import Any

from .organizer import LibraryInventory, _file_name_key, _inventory_generation, _path_key

__all__ = [
    "TargetedInventory",
    "audit_physical_paths",
    "build_targeted_inventory",
    "list_directory_entries",
    "merge_targeted_inventories",
    "resolve_anchor",
]


class TargetedInventory(LibraryInventory):
    """A :class:`LibraryInventory` covering only selected directories."""

    targeted = True
    complete = False

    def __init__(
        self,
        mount_root: str,
        qbit_root: str,
        files: list[dict[str, Any]],
        generation: str,
        *,
        available: bool = True,
        anchor_prefix: str = "",
        inspected_dirs: Iterable[str] | frozenset[str] | None = None,
        absent_dirs: Iterable[str] | frozenset[str] | None = None,
        uncertain_dirs: Iterable[str] | frozenset[str] | None = None,
        directories_scanned: int = 0,
        files_inspected: int = 0,
        truncated: bool = False,
    ) -> None:
        super().__init__(
            mount_root,
            qbit_root,
            files,
            generation,
            available=available,
            anchor_prefix=anchor_prefix,
        )
        self.targeted = True
        self.complete = False
        self.inspected_dirs: frozenset[str] = frozenset(inspected_dirs or ())
        self.absent_dirs: frozenset[str] = frozenset(absent_dirs or ())
        self.uncertain_dirs: frozenset[str] = frozenset(uncertain_dirs or ())
        self.directories_scanned = int(directories_scanned or 0)
        self.files_inspected = int(files_inspected or 0)
        # True when max_entries cut the scan short: the inventory then
        # cannot prove absence/collision-freedom for any unscanned entry.
        self.truncated = bool(truncated)


def _normalize_relative_dir(value: str) -> str:
    """Normalize one requested dir to anchor-relative posix form.

    ``""``, ``"."`` and ``"/"`` all canonicalize to ``""`` (the anchor root).
    Escapes such as ``"../escape"`` are preserved so callers can record
    them as uncertain instead of ever joining them below the anchor.
    """
    normalized = posixpath.normpath(str(value or "").replace("\\", "/"))
    normalized = normalized.lstrip("/")
    if normalized == ".":
        normalized = ""
    return normalized


def resolve_anchor(mount_root: str, qbit_root: str) -> tuple[str, str, str] | None:
    """Resolve ``(mount, anchor, anchor_prefix)`` or None when unavailable.

    Mirrors :func:`build_library_inventory`: the mount is realpath-resolved
    and the direct child matching ``basename(qbit_root)`` (casefold)
    becomes the anchor when present; scandir failures are unavailable,
    never an empty anchor.
    """
    mount = os.path.realpath(mount_root or "")
    if not mount_root or not os.path.isdir(mount):
        return None
    anchor = mount
    root_name = posixpath.basename(qbit_root.rstrip("/"))
    try:
        direct = next((entry.path for entry in os.scandir(mount) if entry.is_dir() and entry.name.casefold() == root_name.casefold()), None)
        if direct:
            anchor = direct
    except OSError:
        return None
    anchor_prefix = ""
    if os.path.realpath(anchor) != mount:
        anchor_prefix = os.path.relpath(anchor, mount).replace(os.sep, "/")
    return mount, anchor, anchor_prefix


def audit_physical_paths(anchor: str, physical_paths: Iterable[str]) -> dict[str, bool | None]:
    """Per-path existence audit under ``anchor``.

    Returns ``{_path_key(path): True|False|None}`` — True exists, False
    reliably absent (``lstat`` FileNotFound), None uncertain (any other
    ``OSError``, escaping symlink parent, or ``../`` escape). Unlike a
    directory listing, an uncertain result here must block mutations that
    rely on the path being absent.
    """
    anchor_real = os.path.realpath(anchor)
    results: dict[str, bool | None] = {}
    for raw in physical_paths:
        normalized = posixpath.normpath(str(raw or "").replace("\\", "/")).lstrip("/")
        key = _path_key(normalized)
        if not normalized or normalized == "." or normalized == ".." or normalized.startswith("../"):
            results[key] = None
            continue
        target = os.path.join(anchor, *normalized.split("/"))
        parent_real = os.path.realpath(os.path.dirname(target))
        if parent_real != anchor_real and not parent_real.startswith(anchor_real + os.sep):
            results[key] = None
            continue
        try:
            os.lstat(target)
        except FileNotFoundError:
            results[key] = False
        except OSError:
            results[key] = None
        else:
            results[key] = True
    return results


def list_directory_entries(anchor: str, relative_dir: str) -> tuple[dict[str, bool] | None, str]:
    """List one anchor-relative directory reliably.

    Returns ``({entry_name: is_dir}, "ok")``, ``(None, "absent")`` when the
    directory itself does not exist, or ``(None, "uncertain")`` on any
    other failure (permission, escaping symlink, unclassifiable entry).
    A missing child in an ``"ok"`` listing is reliable absence proof for
    that child — unlike a bare rclone "directory not found" result.
    """
    anchor_real = os.path.realpath(anchor)
    normalized = _normalize_relative_dir(relative_dir)
    if normalized == ".." or normalized.startswith("../"):
        return None, "uncertain"
    target = os.path.join(anchor, *normalized.split("/")) if normalized else anchor
    target_real = os.path.realpath(target)
    if target_real != anchor_real and not target_real.startswith(anchor_real + os.sep):
        return None, "uncertain"
    try:
        entries = list(os.scandir(target))
    except FileNotFoundError:
        return None, "absent"
    except OSError:
        return None, "uncertain"
    result: dict[str, bool] = {}
    for entry in entries:
        try:
            result[entry.name] = entry.is_dir(follow_symlinks=False)
        except OSError:
            return None, "uncertain"
    return result, "ok"


def build_targeted_inventory(
    mount_root: str,
    qbit_root: str,
    relative_dirs: Iterable[str],
    *,
    max_entries: int = 100_000,
) -> TargetedInventory:
    """Scan only ``relative_dirs`` below the qBittorrent anchor.

    Anchor resolution mirrors :func:`build_library_inventory`: the mount is
    realpath-resolved and the direct child matching
    ``basename(qbit_root)`` (casefold) becomes the anchor when present.
    """
    resolved = resolve_anchor(mount_root, qbit_root)
    if resolved is None:
        mount = os.path.realpath(mount_root or "")
        return TargetedInventory(mount, qbit_root, [], _inventory_generation(False, []), available=False)
    mount, anchor, anchor_prefix = resolved
    anchor_real = os.path.realpath(anchor)

    # Normalize and dedup requested dirs, preserving first-seen order.
    normalized_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for raw_dir in relative_dirs or []:
        normalized = _normalize_relative_dir(str(raw_dir))
        if normalized in seen_dirs:
            continue
        seen_dirs.add(normalized)
        normalized_dirs.append(normalized)

    inspected: set[str] = set()
    absent: set[str] = set()
    uncertain: set[str] = set()
    files: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    directories_scanned = 0
    files_inspected = 0
    truncated = False

    for rel in normalized_dirs:
        if rel == ".." or rel.startswith("../"):
            uncertain.add(rel)
            continue
        target = os.path.join(anchor, *rel.split("/")) if rel else anchor
        # Never follow a directory symlink (or symlinked component) out of
        # the anchor; a non-existent target still resolves lexically inside
        # the anchor and is reported as absent below.
        target_real = os.path.realpath(target)
        if target_real != anchor_real and not target_real.startswith(anchor_real + os.sep):
            uncertain.add(rel)
            continue
        try:
            entries = list(os.scandir(target))
        except FileNotFoundError:
            absent.add(rel)
            continue
        except OSError:
            uncertain.add(rel)
            continue
        inspected.add(rel)
        directories_scanned += 1
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                # An entry that cannot even be classified makes the whole
                # listing unusable as proof of absence for this directory.
                uncertain.add(rel)
                continue
            files_inspected += 1
            if entry.is_symlink():
                real = os.path.realpath(entry.path)
                if real != anchor_real and not real.startswith(anchor_real + os.sep):
                    uncertain.add(rel)
                    continue
            try:
                stat = entry.stat()
            except OSError:
                uncertain.add(rel)
                continue
            if len(files) >= max_entries:
                truncated = True
                uncertain.add(rel)
                continue
            relative = f"{rel}/{entry.name}" if rel else entry.name
            key = _path_key(relative)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            category = relative.split("/", 1)[0] if "/" in relative else ""
            files.append({
                "path": relative,
                "name": entry.name,
                "normalizedName": _file_name_key(entry.name),
                "size": int(stat.st_size),
                "extension": posixpath.splitext(entry.name)[1].lower(),
                "parent": posixpath.dirname(relative),
                "category": category,
            })

    # A directory with any failure is never "inspected": its listing cannot
    # prove a file absent or a destination collision-free.
    inspected -= uncertain
    inventory = TargetedInventory(
        mount,
        qbit_root,
        files,
        _inventory_generation(True, files),
        available=True,
        anchor_prefix=anchor_prefix,
        inspected_dirs=frozenset(inspected),
        absent_dirs=frozenset(absent),
        uncertain_dirs=frozenset(uncertain),
        directories_scanned=directories_scanned,
        files_inspected=files_inspected,
        truncated=truncated,
    )
    inventory._built_at = time.monotonic()
    return inventory


def merge_targeted_inventories(base: TargetedInventory, extra: TargetedInventory) -> TargetedInventory:
    """Union two targeted inventories, deduping files by ``_path_key``.

    If either side is unavailable the base inventory is returned unchanged:
    an unavailable extra must not contribute files, and an unavailable base
    has no trustworthy state to merge into.
    """
    if not base.available:
        return base
    if not extra.available:
        return base
    merged_files: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for item in [*base.files, *extra.files]:
        key = _path_key(str(item.get("path") or ""))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged_files.append(item)
    available = bool(base.available and extra.available)
    merged = TargetedInventory(
        base.mount_root,
        base.qbit_root,
        merged_files,
        _inventory_generation(available, merged_files),
        available=available,
        anchor_prefix=str(getattr(base, "anchor_prefix", "") or ""),
        inspected_dirs=(
            (frozenset(getattr(base, "inspected_dirs", ()) or ()) | frozenset(getattr(extra, "inspected_dirs", ()) or ()))
            - (frozenset(getattr(base, "uncertain_dirs", ()) or ()) | frozenset(getattr(extra, "uncertain_dirs", ()) or ()))
        ),
        absent_dirs=frozenset(getattr(base, "absent_dirs", ()) or ()) | frozenset(getattr(extra, "absent_dirs", ()) or ()),
        uncertain_dirs=frozenset(getattr(base, "uncertain_dirs", ()) or ()) | frozenset(getattr(extra, "uncertain_dirs", ()) or ()),
        directories_scanned=int(getattr(base, "directories_scanned", 0) or 0) + int(getattr(extra, "directories_scanned", 0) or 0),
        files_inspected=int(getattr(base, "files_inspected", 0) or 0) + int(getattr(extra, "files_inspected", 0) or 0),
        truncated=bool(getattr(base, "truncated", False) or getattr(extra, "truncated", False)),
    )
    merged._built_at = time.monotonic()
    return merged
