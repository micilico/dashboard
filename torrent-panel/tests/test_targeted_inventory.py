"""Tests for targeted inventory, selected-only snapshot plans and adaptive polling."""

from __future__ import annotations

import asyncio
import os
import posixpath
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.services import organizer  # noqa: E402
from torrent_panel.services.organizer import (  # noqa: E402
    LibraryInventory,
    _file_name_key,
    _inventory_generation,
    _missing_from_inventory,
    _path_key,
)
from torrent_panel.services.targeted_inventory import (  # noqa: E402
    TargetedInventory,
    build_targeted_inventory,
    merge_targeted_inventories,
)

QBIT_ROOT = "/downloads/qbittorrent"
TORRENT_HASH = "a" * 40


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _mount(tmp_path: Path) -> tuple[str, Path]:
    """Return (mount_root, anchor) with mount/qbittorrent as the anchor."""
    mount = tmp_path / "mount"
    anchor = mount / "qbittorrent"
    anchor.mkdir(parents=True)
    return str(mount), anchor


def _inventory_file(path: str, size: int) -> dict[str, Any]:
    name = posixpath.basename(path)
    return {
        "path": path,
        "name": name,
        "normalizedName": _file_name_key(name),
        "size": size,
        "extension": posixpath.splitext(name)[1].lower(),
        "parent": posixpath.dirname(path),
        "category": path.split("/", 1)[0] if "/" in path else "",
    }


def _torrent(
    name: str = "Movie (2021)",
    *,
    save_path: str = QBIT_ROOT,
    size: int = 100,
) -> dict[str, Any]:
    return {
        "hash": TORRENT_HASH,
        "name": name,
        "state": "pausedUP",
        "progress": 1.0,
        "savePath": save_path,
        "category": "",
        "size": size,
    }


# --- builder ---------------------------------------------------------------


def test_builder_finds_only_requested_dirs_and_counts(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "Movie (2021)" / "Movie (2021).mkv", 123)
    _write(anchor / "Films" / "Movie (2021)" / "poster.jpg", 7)
    # Unrelated sibling trees that must be ignored entirely.
    for index in range(50):
        _write(anchor / "Unrelated" / f"file-{index:02d}.mkv", 10)
    _write(anchor / "Series" / "Show" / "S01E01.mkv", 999)

    inventory = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films/Movie (2021)"])

    assert inventory.available is True
    assert inventory.targeted is True
    assert inventory.complete is False
    paths = [item["path"] for item in inventory.files]
    assert sorted(paths) == [
        "Films/Movie (2021)/Movie (2021).mkv",
        "Films/Movie (2021)/poster.jpg",
    ]
    assert all(not path.startswith(("Unrelated", "Series")) for path in paths)
    assert "Unrelated/file-00.mkv" not in inventory.path_keys
    assert inventory.directories_scanned == 1
    assert inventory.files_inspected == 2
    assert inventory.inspected_dirs == frozenset({"Films/Movie (2021)"})
    assert inventory.absent_dirs == frozenset()
    assert inventory.uncertain_dirs == frozenset()
    assert inventory.generation == _inventory_generation(True, inventory.files)
    assert inventory.built_at > 0

    movie = next(item for item in inventory.files if item["path"].endswith(".mkv"))
    assert set(movie) == {"path", "name", "normalizedName", "size", "extension", "parent", "category"}
    assert movie["name"] == "Movie (2021).mkv"
    assert movie["normalizedName"] == _file_name_key("Movie (2021).mkv")
    assert movie["size"] == 123
    assert movie["extension"] == ".mkv"
    assert movie["parent"] == "Films/Movie (2021)"
    assert movie["category"] == "Films"


def test_builder_anchor_root_and_dedup(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "loose.mkv", 5)
    _write(anchor / "Films" / "nested.mkv", 6)

    inventory = build_targeted_inventory(mount_root, QBIT_ROOT, ["", ".", "/", "./", "\\"])

    assert inventory.inspected_dirs == frozenset({""})
    assert inventory.directories_scanned == 1
    assert inventory.files_inspected == 1
    assert [item["path"] for item in inventory.files] == ["loose.mkv"]
    assert inventory.files[0]["parent"] == ""
    assert inventory.files[0]["category"] == ""


def test_builder_absent_and_escape_dirs(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "present.mkv", 5)

    inventory = build_targeted_inventory(
        mount_root,
        QBIT_ROOT,
        ["Films", "Films/Missing", "./Films/Missing/", "../escape", "..", "a/../../escape2"],
    )

    assert inventory.available is True
    assert inventory.inspected_dirs == frozenset({"Films"})
    assert inventory.absent_dirs == frozenset({"Films/Missing"})
    assert "../escape" in inventory.uncertain_dirs
    assert ".." in inventory.uncertain_dirs
    assert "../escape2" in inventory.uncertain_dirs
    assert inventory.directories_scanned == 1
    assert [item["path"] for item in inventory.files] == ["Films/present.mkv"]


def test_builder_unavailable_mount(tmp_path: Path) -> None:
    inventory = build_targeted_inventory(str(tmp_path / "does-not-exist"), QBIT_ROOT, ["Films"])

    assert inventory.available is False
    assert inventory.targeted is True
    assert inventory.complete is False
    assert inventory.files == []
    assert inventory.generation == _inventory_generation(False, [])
    assert inventory.inspected_dirs == frozenset()
    assert inventory.absent_dirs == frozenset()
    assert inventory.uncertain_dirs == frozenset()
    assert inventory.directories_scanned == 0
    assert inventory.files_inspected == 0

    empty = build_targeted_inventory("", QBIT_ROOT, ["Films"])
    assert empty.available is False


def test_builder_escaping_symlink_entry_is_uncertain(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "real.mkv", 10)
    outside = tmp_path / "outside.mkv"
    _write(outside, 20)
    link = anchor / "Films" / "escape.mkv"
    try:
        os.symlink(outside, link)
    except OSError as exc:  # pragma: no cover - platform without symlinks
        pytest.skip(f"cannot create symlink: {exc}")

    inventory = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films"])

    assert "Films" in inventory.uncertain_dirs
    assert [item["path"] for item in inventory.files] == ["Films/real.mkv"]


# --- merge -----------------------------------------------------------------


def test_merge_dedups_overlapping_dirs_and_sums_counters(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "A" / "a.mkv", 1)
    _write(anchor / "Films" / "B" / "b.mkv", 2)
    _write(anchor / "Films" / "C" / "c.mkv", 3)

    base = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films/A", "Films/B"])
    extra = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films/B", "Films/C"])
    merged = merge_targeted_inventories(base, extra)

    assert merged is not base
    assert merged.available is True
    assert merged.targeted is True
    assert merged.complete is False
    assert [item["path"] for item in merged.files] == [
        "Films/A/a.mkv",
        "Films/B/b.mkv",
        "Films/C/c.mkv",
    ]
    assert len({_path_key(item["path"]) for item in merged.files}) == 3
    assert merged.inspected_dirs == frozenset({"Films/A", "Films/B", "Films/C"})
    assert merged.directories_scanned == base.directories_scanned + extra.directories_scanned
    assert merged.files_inspected == base.files_inspected + extra.files_inspected
    assert merged.generation == _inventory_generation(True, merged.files)


def test_merge_returns_base_when_either_unavailable(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "a.mkv", 1)
    valid = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films"])
    unavailable = build_targeted_inventory(str(tmp_path / "missing"), QBIT_ROOT, ["Films"])

    assert merge_targeted_inventories(unavailable, valid) is unavailable
    assert merge_targeted_inventories(valid, unavailable) is valid


# --- _missing_from_inventory with targeted inventories ---------------------


def _physical_torrent_and_files(save_path: str = QBIT_ROOT) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    torrent = _torrent(save_path=save_path)
    files = [{"name": "Films/Movie (2021)/Movie (2021).mkv", "size": 100}]
    return torrent, files


def test_missing_targeted_present_at_physical_path() -> None:
    torrent, files = _physical_torrent_and_files()
    inventory = TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        [_inventory_file("Films/Movie (2021)/Movie (2021).mkv", 100)],
        "generation",
        inspected_dirs=frozenset({"Films/Movie (2021)"}),
    )

    assert _missing_from_inventory([torrent], [files], inventory) == []


def test_missing_targeted_stricter_than_global_when_file_in_other_dir() -> None:
    torrent, files = _physical_torrent_and_files()
    # Same (name, size) exists in another inspected dir, but the file is
    # absent at its physical path whose parent WAS inspected.
    inventory_files = [_inventory_file("Series/Movie (2021).mkv", 100)]
    targeted = TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        inventory_files,
        "generation",
        inspected_dirs=frozenset({"Films/Movie (2021)", "Series"}),
    )
    global_inventory = LibraryInventory("/mnt", QBIT_ROOT, list(inventory_files), "generation")

    targeted_missing = _missing_from_inventory([torrent], [files], targeted)
    global_missing = _missing_from_inventory([torrent], [files], global_inventory)

    assert [item["hash"] for item in targeted_missing] == [TORRENT_HASH]
    assert global_missing == []


def test_missing_targeted_uninspected_parent_is_missing() -> None:
    torrent, files = _physical_torrent_and_files()
    inventory = TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        [_inventory_file("Series/Movie (2021).mkv", 100)],
        "generation",
        inspected_dirs=frozenset({"Series"}),
    )

    missing = _missing_from_inventory([torrent], [files], inventory)

    assert [item["hash"] for item in missing] == [TORRENT_HASH]


def test_missing_targeted_absent_parent_is_missing() -> None:
    torrent, files = _physical_torrent_and_files()
    inventory = TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        [_inventory_file("Series/Movie (2021).mkv", 100)],
        "generation",
        absent_dirs=frozenset({"Films/Movie (2021)"}),
        inspected_dirs=frozenset({"Series"}),
    )

    missing = _missing_from_inventory([torrent], [files], inventory)

    assert [item["hash"] for item in missing] == [TORRENT_HASH]


def test_missing_targeted_signature_fallback_only_without_physical_path() -> None:
    # savePath outside the qBittorrent root -> physical_path is None, so the
    # legacy (name, size) fallback still applies for targeted inventories.
    torrent, files = _physical_torrent_and_files(save_path="/elsewhere")
    inventory = TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        [_inventory_file("Series/Movie (2021).mkv", 100)],
        "generation",
        inspected_dirs=frozenset({"Series"}),
    )

    assert _missing_from_inventory([torrent], [files], inventory) == []


def test_missing_targeted_via_builder(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Films" / "Movie (2021)" / "Movie (2021).mkv", 100)
    torrent, files = _physical_torrent_and_files()
    inventory = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films/Movie (2021)"])

    assert _missing_from_inventory([torrent], [files], inventory) == []


# --- build_organization_plan with a selected-only snapshot ------------------


class SnapshotFakeQbit:
    """Minimal fake proving snapshot plans never fetch manifests."""

    def __init__(self) -> None:
        self.files_called = False
        self.torrents_called = False

    async def webapi_version(self) -> str:
        return "2.11.4"

    async def files(self, torrent_hash: str) -> list[dict[str, Any]]:
        self.files_called = True
        raise AssertionError("files() must not be called when snapshot is provided")

    async def torrents(self, *, force: bool = False) -> list[dict[str, Any]]:
        self.torrents_called = True
        raise AssertionError("torrents() must not be called when snapshot is provided")


def test_build_organization_plan_with_snapshot_and_targeted_inventory(tmp_path: Path) -> None:
    mount_root, anchor = _mount(tmp_path)
    _write(anchor / "Movie (2021).mkv", 1000)
    inventory = build_targeted_inventory(mount_root, QBIT_ROOT, [""])
    assert inventory.inspected_dirs == frozenset({""})

    torrent = {
        "hash": TORRENT_HASH,
        "name": "Movie (2021)",
        "state": "pausedUP",
        "progress": 1.0,
        "savePath": QBIT_ROOT,
        "category": "",
        "size": 1000,
    }
    files = [{"name": "Movie (2021).mkv", "size": 1000, "priority": 1}]
    qbit = SnapshotFakeQbit()

    plan = asyncio.run(
        organizer.build_organization_plan(
            qbit,
            QBIT_ROOT,
            snapshot=([torrent], [files]),
            inventory=inventory,
        )
    )

    assert qbit.files_called is False
    assert qbit.torrents_called is False
    assert plan["count"] == 1
    assert len(plan["entries"]) == 1
    assert plan["entries"][0]["hash"] == TORRENT_HASH
    assert plan["entries"][0]["kind"] == "film"
    assert plan["missingTorrents"] == []


# --- adaptive polling -------------------------------------------------------


def test_adaptive_poll_delay_sequence_and_caps() -> None:
    assert organizer._ADAPTIVE_POLL_DELAYS == (0.1, 0.2, 0.4, 0.75, 1.0, 2.0)
    assert [organizer._adaptive_poll_delay(attempt, 10.0) for attempt in range(6)] == [
        0.1,
        0.2,
        0.4,
        0.75,
        1.0,
        2.0,
    ]
    # Beyond the table the last delay sticks; negative attempts clamp to 0.
    assert organizer._adaptive_poll_delay(99, 10.0) == 2.0
    assert organizer._adaptive_poll_delay(-3, 10.0) == 0.1
    # poll_seconds caps the delay only when positive.
    assert organizer._adaptive_poll_delay(5, 0.5) == 0.5
    assert organizer._adaptive_poll_delay(3, 0.5) == 0.5
    assert organizer._adaptive_poll_delay(0, 0.05) == 0.05
    assert organizer._adaptive_poll_delay(5, 0.0) == 2.0
    assert organizer._adaptive_poll_delay(5, -1.0) == 2.0


# --- coverage honesty: stat failures / truncation --------------------------


def test_stat_failure_marks_dir_uncertain_not_inspected(tmp_path) -> None:
    import unittest.mock as mock

    mount_root, _anchor = _mount(tmp_path)
    _write(_anchor / "Films" / "broken.mkv", 5)
    _write(_anchor / "Films" / "ok.mkv", 5)
    real_scandir = os.scandir
    collected = []

    class FakeEntry:
        def __init__(self, real):
            self._real = real
            self.name = real.name
            self.path = real.path

        def is_dir(self, follow_symlinks=True):
            return False

        def is_symlink(self):
            return False

        def stat(self, follow_symlinks=True):
            if self.name == "broken.mkv":
                raise PermissionError("denied")
            return self._real.stat(follow_symlinks=follow_symlinks)

    def scandir_gate(path):
        entries = real_scandir(path)
        if str(path).endswith("Films"):
            collected.extend(FakeEntry(entry) for entry in entries)
            return iter(collected)
        return entries

    with mock.patch.object(os, "scandir", scandir_gate):
        inventory = build_targeted_inventory(mount_root, QBIT_ROOT, ["Films"])
    assert inventory.available is True
    assert "Films" in inventory.uncertain_dirs
    assert "Films" not in inventory.inspected_dirs


def test_max_entries_marks_truncated(tmp_path) -> None:
    mount_root, _anchor = _mount(tmp_path)
    for index in range(6):
        _write(_anchor / "Films" / f"f{index}.mkv", 1)
    inventory = build_targeted_inventory(
        mount_root, QBIT_ROOT, ["Films"], max_entries=3
    )
    assert inventory.truncated is True
    assert "Films" in inventory.uncertain_dirs
    assert "Films" not in inventory.inspected_dirs


# --- strict all-videos presence (automatic organization only) --------------


def _season_torrent_and_files() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    torrent = _torrent(name="The.Show.S01.1080p", size=300)
    files = [
        {"name": "The.Show.S01.1080p/The.Show.S01E01.mkv", "size": 100, "priority": 1},
        {"name": "The.Show.S01.1080p/The.Show.S01E02.mkv", "size": 100, "priority": 1},
        {"name": "The.Show.S01.1080p/The.Show.S01E03.mkv", "size": 100, "priority": 1},
    ]
    return torrent, files


def _season_inventory(episodes: dict[str, int]) -> TargetedInventory:
    return TargetedInventory(
        "/mnt",
        QBIT_ROOT,
        [
            _inventory_file(f"The.Show.S01.1080p/The.Show.S01{name}.mkv", size)
            for name, size in episodes.items()
        ],
        "generation",
        inspected_dirs=frozenset({"The.Show.S01.1080p"}),
    )


def test_strict_requires_all_selected_videos() -> None:
    torrent, files = _season_torrent_and_files()
    inventory = _season_inventory({"E01": 100, "E02": 100})
    # Manual default: any present video is enough (unchanged behaviour).
    assert _missing_from_inventory([torrent], [files], inventory) == []
    # Automatic strictness: E03 selected and absent -> missing, counted.
    missing = _missing_from_inventory(
        [torrent], [files], inventory, require_all_videos=True
    )
    assert [item["hash"] for item in missing] == [TORRENT_HASH]
    assert "1 absent(s) sur 3" in missing[0]["reason"]


def test_strict_complete_season_passes() -> None:
    torrent, files = _season_torrent_and_files()
    inventory = _season_inventory({"E01": 100, "E02": 100, "E03": 100})
    assert (
        _missing_from_inventory([torrent], [files], inventory, require_all_videos=True)
        == []
    )


def test_strict_deselected_episode_is_not_required() -> None:
    torrent, files = _season_torrent_and_files()
    files[1]["priority"] = 0  # E02 voluntarily deselected in qBittorrent
    inventory = _season_inventory({"E01": 100, "E03": 100})
    assert (
        _missing_from_inventory([torrent], [files], inventory, require_all_videos=True)
        == []
    )


def test_strict_size_mismatch_counts_as_missing() -> None:
    torrent, files = _season_torrent_and_files()
    inventory = _season_inventory({"E01": 100, "E02": 999, "E03": 100})
    missing = _missing_from_inventory(
        [torrent], [files], inventory, require_all_videos=True
    )
    assert [item["hash"] for item in missing] == [TORRENT_HASH]
    assert "1 absent(s) sur 3" in missing[0]["reason"]
    # Manual default does not apply size coherence either.
    assert _missing_from_inventory([torrent], [files], inventory) == []
