"""Integration tests for the optimized auto-organize critical path.

Covers: forced resume not blocked by a slow post-move rclone refresh,
selected-only manifest fetching with targeted inventory (no global scan),
precise series destination refresh, preparation outside the organize lock,
adaptive poll delays, and missing-file safety without mutations.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_torrent_backend import VALID_HASH, AutoOrganizeFakeQbit  # noqa: E402

from torrent_panel.services import auto_organize as auto_service  # noqa: E402
from torrent_panel.services.auto_organize import (  # noqa: E402
    _poll_delay,
    organize_completed_torrent,
)

QBIT_ROOT = "/home/micilico/downloads/qbittorrent"


class AutoOrganizePerfTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, torrent_overrides=None, mount_files=None, files=None):
        mount = Path(tempfile.mkdtemp())
        library = mount / "qbittorrent"
        library.mkdir(parents=True, exist_ok=True)
        torrent = {
            "hash": VALID_HASH,
            "name": "Dune.2021.1080p.MULTi",
            "state": "uploading",
            "progress": 1,
            "completionOn": 10,
            "remaining": 0,
            "size": 10,
            "category": "films",
            "savePath": QBIT_ROOT,
        }
        torrent.update(torrent_overrides or {})
        qbit = AutoOrganizeFakeQbit()
        qbit.torrents_payload = [torrent]
        qbit.files_payload = {
            VALID_HASH: files or [{"name": "Dune.2021.1080p.MULTi.mkv", "size": 10}]
        }
        if mount_files is None:
            (library / "Dune.2021.1080p.MULTi.mkv").write_bytes(b"0123456789")
        else:
            for relative, content in mount_files.items():
                path = library / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        refresh_calls: list[dict] = []

        async def fake_refresh(**kwargs):
            refresh_calls.append(kwargs)

        return mount, qbit, torrent, refresh_calls, fake_refresh

    async def run_wrapper(
        self, qbit, torrent, fake_refresh, *, mount_root, lock=None, **extra
    ):
        return await organize_completed_torrent(
            qbit,
            VALID_HASH,
            snapshot_torrent=dict(torrent),
            organize_lock=lock if lock is not None else asyncio.Lock(),
            qbit_root=QBIT_ROOT,
            mount_root=str(mount_root),
            refresh_rclone=fake_refresh,
            verify_timeout_seconds=2.0,
            verify_poll_seconds=0.01,
            resume_timeout_seconds=1.0,
            inventory_retry_delay_seconds=0.01,
            **extra,
        )

    async def test_resume_not_blocked_by_slow_destination_refresh(self):
        mount, qbit, torrent, refresh_calls, _fake = self.build()
        gate = asyncio.Event()
        dest_refresh_started = asyncio.Event()

        async def blocking_refresh(**kwargs):
            refresh_calls.append(kwargs)
            if kwargs.get("dirs") == ["qbittorrent/Films/Dune (2021)"] and kwargs.get(
                "recursive"
            ):
                dest_refresh_started.set()
                await gate.wait()

        task = asyncio.create_task(
            self.run_wrapper(qbit, torrent, blocking_refresh, mount_root=mount)
        )
        await asyncio.wait_for(dest_refresh_started.wait(), timeout=5)
        # Forced sharing must be confirmed while the refresh is still blocked.
        for _ in range(500):
            if any(call[0] == "force_start" for call in qbit.calls):
                break
            await asyncio.sleep(0.01)
        self.assertTrue(any(call[0] == "force_start" for call in qbit.calls))
        self.assertEqual(torrent["state"], "forcedUP")
        gate.set()
        result = await asyncio.wait_for(task, timeout=5)
        self.assertEqual(result["status"], "organized")
        self.assertTrue(result["postRefreshOk"])
        self.assertTrue(result["moveConfirmed"])

    async def test_targeted_plan_fetches_only_selected_manifest(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        other_hash = "b" * 40
        other = {
            "hash": other_hash,
            "name": "Other.Movie.2020.1080p",
            "state": "uploading",
            "progress": 1,
            "completionOn": 10,
            "remaining": 0,
            "size": 10,
            "category": "films",
            "savePath": QBIT_ROOT,
        }
        qbit.torrents_payload.append(other)
        qbit.files_payload[other_hash] = [{"name": "Other.Movie.2020.1080p.mkv", "size": 10}]
        # A large unrelated tree that a global walk would have to traverse.
        unrelated = mount / "qbittorrent" / "Series" / "Unrelated"
        for index in range(60):
            season = unrelated / f"Saison {index % 5}"
            season.mkdir(parents=True, exist_ok=True)
            (season / f"ep{index}.mkv").write_bytes(b"x" * 10)
        with mock.patch.object(
            auto_service,
            "build_library_inventory",
            side_effect=AssertionError("global inventory must not run"),
        ):
            result = await self.run_wrapper(
                qbit, torrent, fake_refresh, mount_root=mount
            )
        self.assertEqual(result["status"], "organized")
        files_hashes = {call[1] for call in qbit.calls if call[0] == "files"}
        self.assertEqual(files_hashes, {VALID_HASH})
        self.assertEqual(other["state"], "uploading")

    async def test_series_destination_refresh_is_precise(self):
        mount, qbit, torrent, refresh_calls, fake_refresh = self.build(
            torrent_overrides={
                "name": "The.Show.S07.1080p",
                "category": "series",
                "size": 10,
            },
            mount_files={
                "The.Show.S07.1080p/The.Show.S07E01.mkv": b"0123456789",
            },
            files=[{"name": "The.Show.S07.1080p/The.Show.S07E01.mkv", "size": 10}],
        )
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertEqual(
            result["destinationDirs"], ["qbittorrent/Series/The Show/Saison 7"]
        )
        recursive_category_calls = [
            call
            for call in refresh_calls
            if call.get("dirs") == ["qbittorrent/Series"] and call.get("recursive")
        ]
        self.assertEqual(recursive_category_calls, [])

    async def test_preparation_runs_before_acquiring_lock(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        lock = asyncio.Lock()
        locked_during_resolve: list[bool] = []

        class RecordingResolver:
            async def resolve(self, *args, **kwargs):
                locked_during_resolve.append(lock.locked())
                return {"confidence": "heuristic"}

        result = await self.run_wrapper(
            qbit,
            torrent,
            fake_refresh,
            mount_root=mount,
            lock=lock,
            metadata_resolver=RecordingResolver(),
        )
        self.assertEqual(result["status"], "organized")
        self.assertTrue(locked_during_resolve)
        # First resolution happens during unlocked preparation; the locked
        # revalidation rebuild resolves again while holding the lock.
        self.assertFalse(locked_during_resolve[0])
        self.assertIn(True, locked_during_resolve)

    async def test_missing_files_skip_without_mutation(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build(mount_files={})
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "missing_files")
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_destination_scandir_permission_error_refuses_mutation(self):
        # Collision file exists in the destination folder, but scandir()
        # on that folder raises PermissionError and lstat() on the file
        # is uncertain too: the run must refuse without any mutation.
        import os

        mount, qbit, torrent, _calls, fake_refresh = self.build(
            mount_files={
                "Dune.2021.1080p.MULTi.mkv": b"0123456789",
                "Films/Dune (2021)/Dune.2021.1080p.MULTi.mkv": b"other-content!",
            }
        )
        real_scandir = os.scandir
        real_lstat = os.lstat

        def scandir_gate(path):
            if str(path).endswith("Dune (2021)"):
                raise PermissionError("denied")
            return real_scandir(path)

        def lstat_gate(path):
            if str(path).endswith("Dune.2021.1080p.MULTi.mkv") and "Films" in str(path):
                raise PermissionError("denied")
            return real_lstat(path)

        with (
            mock.patch("torrent_panel.services.targeted_inventory.os.scandir", scandir_gate),
            mock.patch("torrent_panel.services.targeted_inventory.os.lstat", lstat_gate),
        ):
            result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "inventory_uncertain")
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_manual_pause_during_locked_inventory_aborts(self):
        # User pauses while the second (locked revalidation) targeted
        # inventory is being built: the final fresh read before the first
        # mutation must abort with manual_stop and zero mutations.
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        original = auto_service.build_targeted_inventory
        calls = {"n": 0}

        def pausing_builder(mount_root, qbit_root, dirs, **kwargs):
            calls["n"] += 1
            inventory = original(mount_root, qbit_root, dirs, **kwargs)
            if calls["n"] == 2:
                torrent["state"] = "pausedUP"  # user pause mid-revalidation
            return inventory

        with mock.patch.object(auto_service, "build_targeted_inventory", pausing_builder):
            result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "manual_stop")
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_manifest_timeout_during_revalidation_aborts_without_mutation(self):
        mount, qbit0, torrent, _calls, fake_refresh = self.build()

        class FlakyFilesQbit(AutoOrganizeFakeQbit):
            def __init__(self):
                super().__init__()
                self.files_calls = 0

            async def files(self, torrent_hash):
                self.files_calls += 1
                if self.files_calls >= 2:
                    raise TimeoutError("timed out")
                return await super().files(torrent_hash)

        qbit = FlakyFilesQbit()
        qbit.torrents_payload = qbit0.torrents_payload
        qbit.files_payload = qbit0.files_payload
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "manifest_unavailable")
        self.assertGreaterEqual(qbit.files_calls, 3)  # prep + bounded retry (2)
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_lock_released_after_resume_confirmed_and_timings_exposed(self):
        mount, qbit, torrent, refresh_calls, _fake = self.build()
        gate = asyncio.Event()
        dest_refresh_started = asyncio.Event()

        async def blocking_refresh(**kwargs):
            refresh_calls.append(kwargs)
            if kwargs.get("dirs") == ["qbittorrent/Films/Dune (2021)"] and kwargs.get(
                "recursive"
            ):
                dest_refresh_started.set()
                await gate.wait()

        lock = asyncio.Lock()
        task = asyncio.create_task(
            self.run_wrapper(qbit, torrent, blocking_refresh, mount_root=mount, lock=lock)
        )
        await asyncio.wait_for(dest_refresh_started.wait(), timeout=5)
        for _ in range(500):
            if any(call[0] == "force_start" for call in qbit.calls):
                break
            await asyncio.sleep(0.01)
        self.assertTrue(any(call[0] == "force_start" for call in qbit.calls))
        # Refresh still blocked, but the mutation lock must already be free.
        for _ in range(500):
            if not lock.locked():
                break
            await asyncio.sleep(0.01)
        self.assertFalse(lock.locked())
        # Hold the blocked destination refresh for a real interval after
        # the lock is released, so refreshDurationSeconds is a genuine
        # measured duration clearly above the near-instant resume and
        # never collapses to 0.000 after rounding.
        await asyncio.sleep(0.25)
        gate.set()
        result = await asyncio.wait_for(task, timeout=5)
        self.assertEqual(result["status"], "organized")
        for field in (
            "timeToSeedSeconds",
            "resumeDurationSeconds",
            "refreshDurationSeconds",
            "totalDurationSeconds",
        ):
            self.assertIsInstance(result.get(field), (int, float), field)
        self.assertLessEqual(
            result["timeToSeedSeconds"], result["totalDurationSeconds"] + 0.001
        )
        self.assertGreaterEqual(
            result["refreshDurationSeconds"], result["resumeDurationSeconds"]
        )

    def _realistic_refresh(self, mount):
        """Fake rclone RC: refreshing a nonexistent dir fails like the VPS."""
        calls = []

        async def fake_refresh(**kwargs):
            calls.append(kwargs)
            for directory in kwargs.get("dirs") or []:
                if not (mount / directory).exists():
                    raise Exception(
                        f"Rclone RC a signalé une erreur: {directory}: directory not found"
                    )

        return calls, fake_refresh

    async def test_new_film_destination_folder_absent_is_normal(self):
        mount, qbit, torrent, _calls, _fake = self.build()
        calls, realistic = self._realistic_refresh(mount)
        result = await self.run_wrapper(qbit, torrent, realistic, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertTrue(result["moveConfirmed"])
        # The absent destination folder itself is never refreshed
        # non-recursively during revalidation (progressive descent stops
        # at the freshly refreshed parent listing).
        blind = [
            call
            for call in calls
            if call.get("dirs") == ["qbittorrent/Films/Dune (2021)"]
            and not call.get("recursive")
        ]
        self.assertEqual(blind, [])

    async def test_new_series_and_season_absent_is_normal(self):
        mount, qbit, torrent, _calls, _fake = self.build(
            torrent_overrides={
                "name": "The.Show.S07.1080p",
                "category": "series",
                "size": 10,
            },
            mount_files={"The.Show.S07.1080p/The.Show.S07E01.mkv": b"0123456789"},
            files=[{"name": "The.Show.S07.1080p/The.Show.S07E01.mkv", "size": 10}],
        )
        calls, realistic = self._realistic_refresh(mount)
        result = await self.run_wrapper(qbit, torrent, realistic, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        blind = [
            call
            for call in calls
            if call.get("dirs") == ["qbittorrent/Series/The Show/Saison 7"]
            and not call.get("recursive")
        ]
        self.assertEqual(blind, [])

    async def test_new_season_of_existing_series_is_normal(self):
        mount, qbit, torrent, _calls, _fake = self.build(
            torrent_overrides={
                "name": "The.Show.S07.1080p",
                "category": "series",
                "size": 10,
            },
            mount_files={
                "Series/The Show/Saison 6/The.Show.S06E01.mkv": b"0123456789",
                "The.Show.S07.1080p/The.Show.S07E01.mkv": b"0123456789",
            },
            files=[{"name": "The.Show.S07.1080p/The.Show.S07E01.mkv", "size": 10}],
        )
        calls, realistic = self._realistic_refresh(mount)
        result = await self.run_wrapper(qbit, torrent, realistic, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        blind = [
            call
            for call in calls
            if call.get("dirs") == ["qbittorrent/Series/The Show/Saison 7"]
            and not call.get("recursive")
        ]
        self.assertEqual(blind, [])

    async def test_destination_inspection_permission_error_refuses(self):
        import os

        mount, qbit, torrent, _calls, _fake = self.build(
            torrent_overrides={
                "name": "The.Show.S07.1080p",
                "category": "series",
                "size": 10,
            },
            mount_files={
                "Series/The Show/Saison 6/The.Show.S06E01.mkv": b"0123456789",
                "The.Show.S07.1080p/The.Show.S07E01.mkv": b"0123456789",
            },
            files=[{"name": "The.Show.S07.1080p/The.Show.S07E01.mkv", "size": 10}],
        )
        _calls2, realistic = self._realistic_refresh(mount)
        real_scandir = os.scandir

        def scandir_gate(path):
            if str(path).endswith("The Show"):
                raise PermissionError("denied")
            return real_scandir(path)

        with mock.patch(
            "torrent_panel.services.targeted_inventory.os.scandir", scandir_gate
        ):
            result = await self.run_wrapper(qbit, torrent, realistic, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "destination_refresh_failed")
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_collision_detected_despite_destination_read_error(self):
        import os

        mount, qbit, torrent, _calls, _fake = self.build(
            mount_files={
                "Dune.2021.1080p.MULTi.mkv": b"0123456789",
                "Films/Dune (2021)/Dune.2021.1080p.MULTi.mkv": b"other-content!",
            }
        )
        _calls2, realistic = self._realistic_refresh(mount)
        real_scandir = os.scandir

        def scandir_gate(path):
            if str(path).endswith("Dune (2021)"):
                raise PermissionError("denied")
            return real_scandir(path)

        with mock.patch(
            "torrent_panel.services.targeted_inventory.os.scandir", scandir_gate
        ):
            result = await self.run_wrapper(qbit, torrent, realistic, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "collision")
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_manual_pause_during_final_manifest_fetch_aborts(self):
        mount, qbit0, torrent, _calls, fake_refresh = self.build()

        class PausingFinalManifestQbit(AutoOrganizeFakeQbit):
            def __init__(self):
                super().__init__()
                self.files_calls = 0
                self.torrent_ref = None

            async def files(self, torrent_hash):
                self.files_calls += 1
                if self.files_calls >= 3 and self.torrent_ref is not None:
                    # User pause landing during the final manifest fetch:
                    # only a state read *after* this fetch can see it.
                    self.torrent_ref["state"] = "pausedUP"
                return await super().files(torrent_hash)

        qbit = PausingFinalManifestQbit()
        qbit.torrents_payload = qbit0.torrents_payload
        qbit.files_payload = qbit0.files_payload
        qbit.torrent_ref = torrent
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "manual_stop")
        self.assertGreaterEqual(qbit.files_calls, 3)
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    def _season_build(self, *, present, priorities=None):
        files = []
        mount_files = {}
        for episode in ("E01", "E02", "E03"):
            manifest_name = f"The.Show.S01.1080p/The.Show.S01{episode}.mkv"
            entry = {"name": manifest_name, "size": 10}
            if priorities and episode in priorities:
                entry["priority"] = priorities[episode]
            files.append(entry)
            if episode in present:
                mount_files[manifest_name] = b"0123456789"
        return self.build(
            torrent_overrides={
                "name": "The.Show.S01.1080p",
                "category": "series",
                "size": 30,
            },
            mount_files=mount_files,
            files=files,
        )

    async def test_partial_season_skips_with_missing_count_after_retry(self):
        mount, qbit, torrent, refresh_calls, fake_refresh = self._season_build(
            present={"E01", "E02"}
        )
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "missing_files")
        self.assertIn("1 absent(s) sur 3", result["reason"])
        # The bounded retry refreshed the source folder again before giving up.
        source_refreshes = [
            call
            for call in refresh_calls
            if call.get("dirs") == ["qbittorrent/The.Show.S01.1080p"]
            and call.get("recursive")
        ]
        self.assertGreaterEqual(len(source_refreshes), 2)
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    async def test_complete_season_is_organized(self):
        mount, qbit, torrent, _calls, fake_refresh = self._season_build(
            present={"E01", "E02", "E03"}
        )
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertEqual(torrent["state"], "forcedUP")

    async def test_deselected_episode_absent_is_organized(self):
        mount, qbit, torrent, _calls, fake_refresh = self._season_build(
            present={"E01", "E03"}, priorities={"E02": 0}
        )
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertEqual(torrent["state"], "forcedUP")

    async def test_season_episode_size_mismatch_skips(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build(
            torrent_overrides={
                "name": "The.Show.S01.1080p",
                "category": "series",
                "size": 30,
            },
            mount_files={
                "The.Show.S01.1080p/The.Show.S01E01.mkv": b"0123456789",
                "The.Show.S01.1080p/The.Show.S01E02.mkv": b"short",
                "The.Show.S01.1080p/The.Show.S01E03.mkv": b"0123456789",
            },
            files=[
                {"name": "The.Show.S01.1080p/The.Show.S01E01.mkv", "size": 10, "priority": 1},
                {"name": "The.Show.S01.1080p/The.Show.S01E02.mkv", "size": 10, "priority": 1},
                {"name": "The.Show.S01.1080p/The.Show.S01E03.mkv", "size": 10, "priority": 1},
            ],
        )
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["code"], "missing_files")
        self.assertIn("1 absent(s) sur 3", result["reason"])
        call_kinds = [call[0] for call in qbit.calls]
        for forbidden in ("pause", "rename_file", "rename_folder", "set_location", "force_start"):
            self.assertNotIn(forbidden, call_kinds)

    def test_poll_delay_adaptive_and_fixed(self):
        self.assertEqual(_poll_delay(0, 0.5, 10.0), 0.1)
        self.assertEqual(_poll_delay(1, 0.5, 10.0), 0.2)
        self.assertEqual(_poll_delay(2, 0.5, 10.0), 0.4)
        self.assertEqual(_poll_delay(3, 0.5, 10.0), 0.5)
        self.assertEqual(_poll_delay(9, 0.5, 10.0), 0.5)
        self.assertEqual(_poll_delay(9, 0.5, 0.05), 0.05)
        self.assertEqual(_poll_delay(9, 0.5, 10.0, adaptive=False), 0.5)
        self.assertEqual(_poll_delay(0, 0.01, 10.0), 0.01)


if __name__ == "__main__":
    unittest.main()
