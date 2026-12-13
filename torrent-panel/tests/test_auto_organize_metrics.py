"""Timing-metrics tests for the automatic organization critical path.

Covers the corrected parallel post-move refresh timing (refresh durations
measured inside the refresh task, not conflated with the forced resume),
per-workflow timing fields on the result dict, semaphore-wait splitting,
rename-metrics surfacing, bucket aggregates, and the media-automation
persistence of the new fields. Request counts recorded by the real
qBittorrent/rclone clients are asserted only for shape here (the fake
clients bypass them); counting itself is covered with the real client.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_torrent_backend import VALID_HASH, AutoOrganizeFakeQbit, FakeQbit  # noqa: E402

from torrent_panel.services import auto_organize as auto_service  # noqa: E402
from torrent_panel.services.auto_organize import (  # noqa: E402
    _attach_timing_aggregates,
    _refresh_one_dir,
    organize_completed_torrent,
)
from torrent_panel.services.media_automation import (  # noqa: E402
    MediaAutomationConfig,
    MediaAutomationManager,
)

QBIT_ROOT = "/home/micilico/downloads/qbittorrent"
OTHER_HASH = "b" * 40


class SlowForceQbit(AutoOrganizeFakeQbit):
    """Force-start only becomes effective after N further torrents() polls."""

    def __init__(self, *, polls: int = 30):
        super().__init__()
        self._force_polls = polls
        self._force_pending: int | None = None

    async def set_force_start_many(self, hashes, enabled):
        self.calls.append(("force_start", list(hashes), enabled))
        if enabled:
            self._force_pending = self._force_polls
            for torrent in self.torrents_payload:
                if torrent.get("hash") in hashes:
                    torrent["forceStart"] = True
                    torrent["force_start"] = True

    async def torrents(self, *, force=False):
        payload = await super().torrents(force=force)
        if self._force_pending is not None:
            self._force_pending -= 1
            if self._force_pending <= 0:
                self._force_pending = None
                for torrent in payload:
                    if torrent.get("forceStart") is True and float(torrent.get("progress") or 0) >= 1:
                        torrent["state"] = "forcedUP"
        return payload


class AutoOrganizeMetricsTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, hash_value=VALID_HASH, torrent_name="Dune.2021.1080p.MULTi", file_name="Dune.2021.1080p.MULTi.mkv", qbit=None):
        mount = Path(tempfile.mkdtemp())
        library = mount / "qbittorrent"
        library.mkdir(parents=True, exist_ok=True)
        torrent = {
            "hash": hash_value,
            "name": torrent_name,
            "state": "uploading",
            "progress": 1,
            "completionOn": 10,
            "remaining": 0,
            "size": 10,
            "category": "films",
            "savePath": QBIT_ROOT,
        }
        qbit = qbit if qbit is not None else AutoOrganizeFakeQbit()
        qbit.torrents_payload = [torrent]
        qbit.files_payload = {hash_value: [{"name": file_name, "size": 10}]}
        (library / file_name).write_bytes(b"0123456789")
        refresh_calls: list[dict] = []

        async def fake_refresh(**kwargs):
            refresh_calls.append(kwargs)

        return mount, qbit, torrent, refresh_calls, fake_refresh

    async def run_wrapper(
        self, qbit, torrent, fake_refresh, *, mount_root, hash_value=VALID_HASH, lock=None, detection_mono=None, **extra
    ):
        return await organize_completed_torrent(
            qbit,
            hash_value,
            snapshot_torrent=dict(torrent),
            organize_lock=lock if lock is not None else asyncio.Lock(),
            qbit_root=QBIT_ROOT,
            mount_root=str(mount_root),
            refresh_rclone=fake_refresh,
            verify_timeout_seconds=2.0,
            verify_poll_seconds=0.01,
            resume_timeout_seconds=2.0,
            inventory_retry_delay_seconds=0.01,
            detection_mono=detection_mono,
            **extra,
        )

    def build_manager(self):
        temp_dir = Path(tempfile.mkdtemp())
        qbit = FakeQbit()
        manager = MediaAutomationManager(
            qbit,
            MediaAutomationConfig(
                enabled=True,
                poll_seconds=8,
                debounce_seconds=1,
                jellyfin_delay_seconds=0,
                max_rclone_retries=1,
                max_mount_retries=1,
                max_jellyfin_retries=1,
                history_limit=10,
                state_path=temp_dir / "state.json",
                mount_path=str(temp_dir),
                rclone_refresh_mode="rc",
                rclone_rc_refresh_url="http://127.0.0.1:5572/vfs/refresh",
                rclone_rc_refresh_dir="",
                rclone_systemd_unit="",
                rclone_systemd_restart_cmd="",
                jellyfin_api_url="http://127.0.0.1:8096",
                jellyfin_api_key="token",
                jellyfin_library_map={"films": "lib-films", "series": "lib-series"},
                jellyfin_global_fallback=True,
            ),
        )
        return qbit, manager

    async def test_fast_refresh_slow_resume_timing_corrected(self):
        _mount, qbit, torrent, _calls, fake_refresh = self.build(qbit=SlowForceQbit(polls=30))
        mount = _mount
        detection_mono = time.monotonic() - 0.25
        result = await self.run_wrapper(
            qbit, torrent, fake_refresh, mount_root=mount, detection_mono=detection_mono
        )
        self.assertEqual(result["status"], "organized")
        # Refresh is instant; the delayed forced confirmation dominates.
        self.assertLess(result["refreshDurationSeconds"], result["resumeDurationSeconds"])
        self.assertLess(result["destinationRefreshSeconds"], result["resumeDurationSeconds"])
        self.assertLess(result["destinationRefreshSeconds"], 1.0)
        # Detection ref predates the wrapper start by 0.25s.
        self.assertGreaterEqual(
            result["detectionToSeedSeconds"], result["timeToSeedSeconds"]
        )
        self.assertEqual(result["organizationDurationSeconds"], result["totalDurationSeconds"])
        self.assertGreater(result["pausedDurationSeconds"], 0)
        self.assertGreaterEqual(result["lockWaitSeconds"], 0)
        self.assertGreaterEqual(result["lockHeldSeconds"], 0)
        self.assertGreaterEqual(result["preparationSeconds"], 0)
        self.assertGreaterEqual(result["lockedRevalidationSeconds"], 0)
        # Fake clients bypass the real recording clients: shapes only.
        self.assertIsInstance(result["qbitRequestCounts"], dict)
        self.assertIsInstance(result["rcloneRequestCounts"], dict)
        self.assertEqual(result["rcloneCoalescedCalls"], 0)
        self.assertGreaterEqual(result["rclonePhysicalCalls"], 1)
        self.assertIn("sourceParentSeconds", result)
        self.assertIn("destinationAfterSeconds", result)

    async def test_slow_refresh_fast_resume_timing_corrected(self):
        # SlowForceQbit keeps the confirmed-pause -> forced-confirmation
        # window open for a fixed number of confirmation polls, so
        # pausedDurationSeconds is a real measured interval (> 1 ms after
        # rounding) instead of depending on wall-clock scheduling between
        # the immediate fake pause and the immediate fake force-start.
        # The destination refresh stays blocked on the gate well past that
        # (still fast) confirmation, preserving the refresh > resume split.
        mount, qbit, torrent, refresh_calls, _fake = self.build(qbit=SlowForceQbit(polls=25))
        gate = asyncio.Event()
        dest_refresh_started = asyncio.Event()

        async def blocking_refresh(**kwargs):
            refresh_calls.append(kwargs)
            if kwargs.get("dirs") == ["qbittorrent/Films/Dune (2021)"] and kwargs.get("recursive"):
                dest_refresh_started.set()
                await gate.wait()

        task = asyncio.create_task(
            self.run_wrapper(qbit, torrent, blocking_refresh, mount_root=mount)
        )
        await asyncio.wait_for(dest_refresh_started.wait(), timeout=5)
        for _ in range(500):
            if torrent["state"] == "forcedUP":
                break
            await asyncio.sleep(0.01)
        self.assertTrue(any(call[0] == "force_start" for call in qbit.calls))
        self.assertEqual(torrent["state"], "forcedUP")
        # Hold the destination refresh blocked well past the (fast)
        # resume confirmation so the two durations separate clearly.
        await asyncio.sleep(0.25)
        gate.set()
        result = await asyncio.wait_for(task, timeout=5)
        self.assertEqual(result["status"], "organized")
        self.assertGreater(result["destinationRefreshSeconds"], result["resumeDurationSeconds"])
        self.assertIsInstance(result["sourceCleanupRefreshSeconds"], (int, float))
        self.assertGreaterEqual(
            result["refreshDurationSeconds"], result["destinationRefreshSeconds"]
        )
        self.assertGreater(result["pausedDurationSeconds"], 0)

    async def test_two_concurrent_workflows_isolated_timings(self):
        # SlowForceQbit(polls=25) gives the confirmed-pause -> resume-confirm
        # window a deterministic simulated latency (~25 polls at the 0.01s
        # verify cadence), so pausedDurationSeconds cannot round to 0.000.
        mount_a, qbit_a, torrent_a, _calls_a, refresh_a = self.build(
            qbit=SlowForceQbit(polls=25)
        )
        mount_b, qbit_b, torrent_b, _calls_b, refresh_b = self.build(
            hash_value=OTHER_HASH,
            torrent_name="Arrival.2016.1080p.MULTi",
            file_name="Arrival.2016.1080p.MULTi.mkv",
            qbit=SlowForceQbit(polls=25),
        )
        lock = asyncio.Lock()
        result_a, result_b = await asyncio.gather(
            self.run_wrapper(qbit_a, torrent_a, refresh_a, mount_root=mount_a, lock=lock),
            self.run_wrapper(
                qbit_b, torrent_b, refresh_b, mount_root=mount_b, hash_value=OTHER_HASH, lock=lock
            ),
        )
        self.assertEqual(result_a["status"], "organized")
        self.assertEqual(result_b["status"], "organized")
        self.assertIsNot(result_a, result_b)
        self.assertEqual(result_a["hash"], VALID_HASH)
        self.assertEqual(result_b["hash"], OTHER_HASH)
        for result in (result_a, result_b):
            self.assertGreater(result["totalDurationSeconds"], 0)
            self.assertEqual(
                result["organizationDurationSeconds"], result["totalDurationSeconds"]
            )
            self.assertGreater(result["pausedDurationSeconds"], 0)
            self.assertGreaterEqual(result["lockWaitSeconds"], 0)
            self.assertGreaterEqual(result["lockHeldSeconds"], 0)
            self.assertIsInstance(result["qbitRequestCounts"], dict)
            self.assertIsInstance(result["rcloneRequestCounts"], dict)

    async def test_rename_metrics_surfaced(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertIn("renameMetrics", result)
        rename_metrics = result["renameMetrics"]
        self.assertGreaterEqual(rename_metrics["fileOps"], 1)
        self.assertGreaterEqual(rename_metrics["postsSucceeded"], 1)
        self.assertIn("pausePostSeconds", rename_metrics)
        self.assertEqual(result["renameFileOps"], rename_metrics["fileOps"])
        self.assertEqual(result["renamePostsAttempted"], rename_metrics["postsAttempted"])

    async def test_refresh_one_dir_semaphore_wait_measured(self):
        semaphore = asyncio.Semaphore(1)
        await semaphore.acquire()
        calls: list[dict] = []

        async def fake_refresh(**kwargs):
            calls.append(kwargs)

        metrics: dict = {"rcloneCalls": []}
        task = asyncio.create_task(
            _refresh_one_dir(
                fake_refresh,
                "qbittorrent/Films",
                False,
                VALID_HASH,
                "source",
                semaphore=semaphore,
                metrics=metrics,
                bucket="source:parent",
            )
        )
        await asyncio.sleep(0.2)
        self.assertEqual(calls, [])
        self.assertEqual(metrics["rcloneCalls"], [])
        semaphore.release()
        error = await asyncio.wait_for(task, timeout=2)
        self.assertIsNone(error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(metrics["rcloneCalls"]), 1)
        record = metrics["rcloneCalls"][0]
        self.assertEqual(record["bucket"], "source:parent")
        self.assertEqual(record["outcome"], "ok")
        self.assertGreaterEqual(record["semaphoreWaitSeconds"], 0.15)

    def test_attach_timing_aggregates_buckets(self):
        metrics = {
            "rcloneCalls": [
                {"phase": "source", "bucket": "source:parent", "rcSeconds": 0.1, "semaphoreWaitSeconds": 0.01, "outcome": "ok"},
                {"phase": "source", "bucket": "source:child", "rcSeconds": 0.2, "semaphoreWaitSeconds": 0.0, "outcome": "ok"},
                {"phase": "source-retry", "bucket": "source-retry:parent", "rcSeconds": 0.05, "semaphoreWaitSeconds": 0.0, "outcome": "ok"},
                {"phase": "destination-revalidation", "bucket": "destination-revalidation", "rcSeconds": 0.3, "semaphoreWaitSeconds": 0.02, "outcome": "ok"},
                {"phase": "post-move-destination", "bucket": "post-move-destination:child", "rcSeconds": 0.4, "semaphoreWaitSeconds": 0.0, "outcome": "ok"},
                {"phase": "post-move-source", "bucket": "post-move-source:parent", "rcSeconds": 0.15, "semaphoreWaitSeconds": 0.0, "outcome": "ok"},
            ],
            "retrySleepSeconds": 0.5,
            "inventoryScanSeconds": 0.07,
        }
        result: dict = {}
        _attach_timing_aggregates(result, metrics)
        self.assertAlmostEqual(result["sourceParentSeconds"], 0.15)
        self.assertAlmostEqual(result["sourceChildSeconds"], 0.2)
        self.assertAlmostEqual(result["destinationBeforeSeconds"], 0.3)
        self.assertAlmostEqual(result["destinationAfterSeconds"], 0.4)
        self.assertAlmostEqual(result["sourceCleanupSeconds"], 0.15)
        self.assertEqual(result["rclonePhysicalCalls"], 6)
        self.assertAlmostEqual(result["rclonePhysicalSeconds"], 1.2)
        self.assertAlmostEqual(result["rcloneSemaphoreWaitSeconds"], 0.03)
        self.assertAlmostEqual(result["rcloneRetrySleepSeconds"], 0.5)
        self.assertAlmostEqual(result["inventoryScanSeconds"], 0.07)
        # Safe on empty metrics.
        empty: dict = {}
        _attach_timing_aggregates(empty, {"rcloneCalls": []})
        self.assertEqual(empty["rclonePhysicalCalls"], 0)

    async def test_close_processing_records_attaches_workflow_duration(self):
        _qbit, manager = self.build_manager()
        entry = manager._create_history_entry(
            {"hash": VALID_HASH, "name": "Dune", "category": "films", "completionOn": 10}
        )
        manager._processing.publish(VALID_HASH, "queued", name="Dune")
        await asyncio.sleep(0.02)
        manager._processing.publish(VALID_HASH, "completed", reason="done")
        manager._close_processing_records([entry])
        self.assertIsInstance(entry["processing"]["durationSeconds"], float)
        self.assertEqual(
            entry["processing"]["workflowDurationSeconds"],
            entry["processing"]["durationSeconds"],
        )
        self.assertEqual(
            entry["organize"]["workflowDurationSeconds"],
            entry["processing"]["durationSeconds"],
        )
        self.assertGreater(entry["processing"]["workflowDurationSeconds"], 0)

    async def test_attempt_organize_copies_timing_extras_and_detection_kwarg(self):
        _qbit, manager = self.build_manager()
        manager._config = MediaAutomationConfig(
            **{**manager._config.__dict__, "auto_organize_enabled": True, "auto_organize_qbit_root": QBIT_ROOT}
        )
        entry = manager._create_history_entry(
            {"hash": VALID_HASH, "name": "Dune", "category": "films", "completionOn": 10}
        )
        manager._processing.publish(VALID_HASH, "queued", name="Dune")
        captured: dict = {}

        async def fake_organize(qbit, torrent_hash, **kwargs):
            captured.update(kwargs)
            return {
                "status": "organized",
                "reason": "ok",
                "code": "",
                "moveConfirmed": True,
                "postRefreshOk": True,
                "kind": "film",
                "detectionToSeedSeconds": 1.5,
                "pausedDurationSeconds": 0.5,
                "lockWaitSeconds": 0.1,
                "lockHeldSeconds": 2.0,
                "preparationSeconds": 0.3,
                "lockedRevalidationSeconds": 0.4,
                "organizationDurationSeconds": 3.0,
                "sourceParentSeconds": 0.1,
                "sourceChildSeconds": 0.2,
                "destinationBeforeSeconds": 0.3,
                "destinationAfterSeconds": 0.4,
                "sourceCleanupSeconds": 0.05,
                "destinationRefreshSeconds": 0.4,
                "sourceCleanupRefreshSeconds": 0.05,
                "inventoryScanSeconds": 0.6,
                "inventorySemaphoreWaitSeconds": 0.01,
                "metadataPrewarmSeconds": 0.2,
                "metadataCacheOutcome": "hit",
                "jellyfinMetadataSeconds": 0.15,
                "tmdbMetadataSeconds": float("inf"),
                "planBuildSeconds": 0.07,
                "auditSeconds": 0.09,
                "rcloneCoalescedCalls": 2,
                "renameMetrics": {"fileOps": 1, "pausePostSeconds": 0.0},
                "qbitRequestCounts": {"/api/v2/torrents/files": {"calls": 3, "durationSeconds": 0.03}},
                "rcloneRequestCounts": {"rc": {"calls": 1, "durationSeconds": 0.2}},
            }

        with mock.patch(
            "torrent_panel.services.media_automation.organize_completed_torrent",
            new=fake_organize,
        ):
            await manager._attempt_organize(
                [entry], {VALID_HASH: {"hash": VALID_HASH, "name": "Dune"}}
            )
        self.assertIn("detection_mono", captured)
        self.assertIsInstance(captured["detection_mono"], float)
        organize = entry["organize"]
        self.assertEqual(organize["detectionToSeedSeconds"], 1.5)
        self.assertEqual(organize["pausedDurationSeconds"], 0.5)
        self.assertEqual(organize["lockHeldSeconds"], 2.0)
        self.assertEqual(organize["destinationRefreshSeconds"], 0.4)
        self.assertEqual(organize["inventoryScanSeconds"], 0.6)
        self.assertEqual(organize["metadataCacheOutcome"], "hit")
        self.assertEqual(organize["renameMetrics"], {"fileOps": 1, "pausePostSeconds": 0.0})
        self.assertEqual(organize["qbitRequestCounts"]["/api/v2/torrents/files"]["calls"], 3)
        self.assertEqual(organize["rcloneCoalescedCalls"], 2)
        self.assertEqual(organize["auditSeconds"], 0.09)
        # Non-finite numbers are not copied; workflow duration is absent here.
        self.assertNotIn("tmdbMetadataSeconds", organize)
        self.assertNotIn("workflowDurationSeconds", organize)

    async def test_refresh_rclone_coalescing_preserved(self):
        _qbit, manager = self.build_manager()
        calls: list[dict] = []

        async def counting_inner(**kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0.05)

        manager._refresh_rclone_inner = counting_inner
        await asyncio.gather(
            manager.refresh_rclone(dirs=["qbittorrent"]),
            manager.refresh_rclone(dirs=["qbittorrent"]),
        )
        self.assertEqual(len(calls), 1)


    async def test_preparation_and_revalidation_metrics_not_overwritten(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        original_builder = auto_service.build_targeted_inventory
        scan_calls = {"n": 0}

        def slow_first_builder(mount_root, qbit_root, dirs, **kwargs):
            scan_calls["n"] += 1
            if scan_calls["n"] == 1:
                time.sleep(0.3)  # slow first (prep) scan, in the worker thread
            return original_builder(mount_root, qbit_root, dirs, **kwargs)

        class MissThenHitResolver:
            def __init__(self):
                self.calls = 0

            async def resolve_with_outcome(self, title, kind, year=None):
                self.calls += 1
                if self.calls == 1:
                    await asyncio.sleep(0.2)
                    return (
                        {"confidence": "heuristic", "status": "heuristic"},
                        {
                            "cache": "miss",
                            "semaphoreWaitSeconds": 0.0,
                            "jellyfinSeconds": 0.2,
                            "tmdbSeconds": None,
                        },
                    )
                return (
                    {"confidence": "heuristic", "status": "heuristic"},
                    {
                        "cache": "hit",
                        "semaphoreWaitSeconds": 0.0,
                        "jellyfinSeconds": None,
                        "tmdbSeconds": None,
                    },
                )

            async def resolve(self, title, kind, year=None):
                result, _outcome = await self.resolve_with_outcome(title, kind, year)
                return result

        with (
            mock.patch.object(
                auto_service, "build_targeted_inventory", slow_first_builder
            ),
            self.assertLogs("torrent_panel.auto_organize", level="INFO") as captured,
        ):
            result = await self.run_wrapper(
                qbit,
                torrent,
                fake_refresh,
                mount_root=mount,
                metadata_resolver=MissThenHitResolver(),
            )
        self.assertEqual(result["status"], "organized")
        # The INFO synthesis keeps both passages identifiable: slow prep
        # scan + miss, then fast revalidation + hit.
        summary_line = next(
            line for line in captured.output if "phase=completed" in line
        )
        self.assertIn("preparation_metadata_cache=miss", summary_line)
        self.assertIn("revalidation_metadata_cache=hit", summary_line)
        self.assertRegex(
            summary_line, r"preparation_inventory_scan_seconds=0\.3\d*"
        )
        self.assertIn("preparation_plan_build_seconds=", summary_line)
        self.assertIn("revalidation_plan_build_seconds=", summary_line)
        # First passage is preserved, not overwritten by the second.
        self.assertGreaterEqual(result["preparationInventoryScanSeconds"], 0.25)
        self.assertLess(
            result["revalidationInventoryScanSeconds"],
            result["preparationInventoryScanSeconds"],
        )
        self.assertEqual(result["preparationMetadataCacheOutcome"], "miss")
        self.assertEqual(result["revalidationMetadataCacheOutcome"], "hit")
        self.assertGreaterEqual(result["preparationMetadataPrewarmSeconds"], 0.15)
        for field in (
            "preparationPlanBuildSeconds",
            "revalidationPlanBuildSeconds",
            "preparationInventorySemaphoreWaitSeconds",
            "revalidationInventorySemaphoreWaitSeconds",
        ):
            self.assertIn(field, result, field)

    async def test_paused_duration_unknown_when_left_paused(self):
        _mount, qbit, torrent, _calls, fake_refresh = self.build()
        qbit.force_is_effective = False
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=_mount)
        self.assertEqual(result["status"], "partial_failure")
        self.assertIsNone(result["pausedDurationSeconds"])
        self.assertFalse(result["pausedDurationComplete"])
        self.assertIn("pauseRequestSeconds", result)
        self.assertIn("pauseConfirmationWaitSeconds", result)

    async def test_paused_duration_complete_on_success(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        result = await self.run_wrapper(qbit, torrent, fake_refresh, mount_root=mount)
        self.assertEqual(result["status"], "organized")
        self.assertTrue(result["pausedDurationComplete"])
        self.assertGreaterEqual(result["pausedDurationSeconds"], 0)
        self.assertGreaterEqual(result["pauseRequestSeconds"], 0)
        self.assertGreaterEqual(result["pauseConfirmationWaitSeconds"], 0)

    async def test_parallel_stage_closed_when_refresh_finishes_first(self):
        _mount, qbit, torrent, _calls, fake_refresh = self.build(
            qbit=SlowForceQbit(polls=30)
        )
        from torrent_panel.services.processing_progress import (
            ProcessingProgressRegistry,
        )

        registry = ProcessingProgressRegistry()
        result = await self.run_wrapper(
            qbit,
            torrent,
            fake_refresh,
            mount_root=_mount,
            progress_callback=registry.publish,
        )
        self.assertEqual(result["status"], "organized")
        record = registry.get(VALID_HASH)
        self.assertIsNotNone(record)
        # Refresh finished almost immediately; its segment must have been
        # closed well before the slow resume confirmation.
        self.assertLess(
            record["stageDurations"]["refreshing_destination"],
            result["resumeDurationSeconds"],
        )
        self.assertGreaterEqual(
            record["stageDurations"]["resuming"],
            result["resumeDurationSeconds"] * 0.8,
        )
        self.assertEqual(record["activeStages"], [])

    async def test_parallel_stage_closed_when_resume_finishes_first(self):
        mount, qbit, torrent, refresh_calls, _fake = self.build()
        gate = asyncio.Event()
        dest_started = asyncio.Event()

        async def blocking_refresh(**kwargs):
            refresh_calls.append(kwargs)
            if kwargs.get("dirs") == ["qbittorrent/Films/Dune (2021)"] and kwargs.get(
                "recursive"
            ):
                dest_started.set()
                await gate.wait()

        from torrent_panel.services.processing_progress import (
            ProcessingProgressRegistry,
        )

        registry = ProcessingProgressRegistry()
        task = asyncio.create_task(
            self.run_wrapper(
                qbit,
                torrent,
                blocking_refresh,
                mount_root=mount,
                progress_callback=registry.publish,
            )
        )
        await asyncio.wait_for(dest_started.wait(), timeout=5)
        for _ in range(500):
            if any(call[0] == "force_start" for call in qbit.calls):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        gate.set()
        result = await asyncio.wait_for(task, timeout=5)
        self.assertEqual(result["status"], "organized")
        record = registry.get(VALID_HASH)
        self.assertIsNotNone(record)
        self.assertLessEqual(
            record["stageDurations"]["resuming"],
            result["resumeDurationSeconds"] * 1.5 + 0.1,
        )
        self.assertGreaterEqual(
            record["stageDurations"]["refreshing_destination"],
            result["refreshDurationSeconds"] * 0.7,
        )

    async def test_preparing_stage_not_premature_waiting_lock(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        from torrent_panel.services.processing_progress import (
            ProcessingProgressRegistry,
        )

        registry = ProcessingProgressRegistry()
        result = await self.run_wrapper(
            qbit,
            torrent,
            fake_refresh,
            mount_root=mount,
            progress_callback=registry.publish,
        )
        self.assertEqual(result["status"], "organized")
        record = registry.get(VALID_HASH)
        self.assertEqual(record["stages"][0], "preparing")
        self.assertEqual(record["name"], torrent["name"])
        self.assertIn("waiting_lock", record["stages"])
        self.assertGreater(
            record["stages"].index("waiting_lock"),
            record["stages"].index("analyzing"),
        )

    async def test_summary_log_line_contains_key_metrics(self):
        mount, qbit, torrent, _calls, fake_refresh = self.build()
        with self.assertLogs("torrent_panel.auto_organize", level="INFO") as captured:
            result = await self.run_wrapper(
                qbit, torrent, fake_refresh, mount_root=mount
            )
        self.assertEqual(result["status"], "organized")
        text = "\n".join(captured.output)
        for token in (
            "phase=completed",
            "preparation_seconds=",
            "source_parent_seconds=",
            "preparation_inventory_scan_seconds=",
            "preparation_metadata_cache=",
            "revalidation_inventory_scan_seconds=",
            "revalidation_metadata_cache=",
            "revalidation_plan_build_seconds=",
            "locked_revalidation_seconds=",
            "pause_seconds=",
            "rename_files=",
            "rename_posts_seconds=",
            "qbit_calls=",
            "rclone_calls=",
            "detection_to_seed_seconds=",
        ):
            self.assertIn(token, text)

    async def test_new_timing_fields_persist_through_save_and_reload(self):
        _qbit, manager = self.build_manager()
        manager._config = MediaAutomationConfig(
            **{**manager._config.__dict__, "auto_organize_enabled": True, "auto_organize_qbit_root": QBIT_ROOT}
        )
        entry = manager._create_history_entry(
            {"hash": VALID_HASH, "name": "Dune", "category": "films", "completionOn": 10}
        )

        async def fake_organize(qbit, torrent_hash, **kwargs):
            return {
                "status": "organized",
                "reason": "ok",
                "code": "",
                "moveConfirmed": True,
                "postRefreshOk": True,
                "kind": "film",
                "rclonePhysicalCalls": 7,
                "rclonePhysicalSeconds": 1.25,
                "rcloneSemaphoreWaitSeconds": 0.05,
                "rcloneRetrySleepSeconds": 0.5,
                "rcloneFollowerWaitSeconds": 0.02,
                "rcloneLogicalCalls": 9,
                "pauseRequestSeconds": 0.01,
                "pauseConfirmationWaitSeconds": 0.02,
                "pausedDurationSeconds": 0.4,
                "pausedDurationComplete": True,
                "preparationInventoryScanSeconds": 0.3,
                "revalidationInventoryScanSeconds": 0.01,
                "preparationMetadataCacheOutcome": "miss",
                "revalidationMetadataCacheOutcome": "hit",
                "preparationMetadataPrewarmSeconds": 0.2,
                "revalidationMetadataPrewarmSeconds": 0.0,
                "preparationPlanBuildSeconds": 0.02,
                "revalidationPlanBuildSeconds": 0.02,
                "preparationInventorySemaphoreWaitSeconds": 0.0,
                "revalidationInventorySemaphoreWaitSeconds": 0.0,
            }

        with mock.patch(
            "torrent_panel.services.media_automation.organize_completed_torrent",
            new=fake_organize,
        ):
            await manager._attempt_organize(
                [entry], {VALID_HASH: {"hash": VALID_HASH, "name": "Dune"}}
            )
        manager._processing.publish(VALID_HASH, "completed", reason="done")
        manager._close_processing_records([entry])
        manager._save_state()
        reloaded = MediaAutomationManager(FakeQbit(), manager._config)
        reloaded._load_state()
        self.assertEqual(len(reloaded._history), 1)
        organize = reloaded._history[0]["organize"]
        for field in (
            "rclonePhysicalCalls",
            "rclonePhysicalSeconds",
            "rcloneSemaphoreWaitSeconds",
            "rcloneRetrySleepSeconds",
            "rcloneFollowerWaitSeconds",
            "rcloneLogicalCalls",
            "pauseRequestSeconds",
            "pauseConfirmationWaitSeconds",
            "pausedDurationSeconds",
            "pausedDurationComplete",
            "preparationInventoryScanSeconds",
            "revalidationInventoryScanSeconds",
            "preparationMetadataCacheOutcome",
            "revalidationMetadataCacheOutcome",
            "workflowDurationSeconds",
        ):
            self.assertIn(field, organize, field)
        self.assertEqual(organize["rclonePhysicalCalls"], 7)
        self.assertEqual(organize["preparationMetadataCacheOutcome"], "miss")
        self.assertEqual(organize["revalidationMetadataCacheOutcome"], "hit")
        # The API payload shape carries the same persisted entries.
        snapshot = reloaded.snapshot()
        self.assertEqual(
            snapshot["entries"][0]["organize"]["rclonePhysicalCalls"], 7
        )


    async def test_rclone_coalescing_counts_physical_once_across_scopes(self):
        # Two workflows (distinct request-stats scopes) refreshing the same
        # dir concurrently through the real MediaAutomationManager
        # singleflight: exactly one physical call, follower counted once
        # as coalesced, and neither workflow double-counts the physical call.
        _qbit, manager = self.build_manager()
        from torrent_panel.services.request_stats import request_stats_scope

        inner_calls: list[dict] = []

        async def slow_inner(**kwargs):
            inner_calls.append(kwargs)
            await asyncio.sleep(0.3)

        manager._refresh_rclone_inner = slow_inner

        async def run_scoped(metrics):
            with request_stats_scope() as stats:
                error = await _refresh_one_dir(
                    manager.refresh_rclone,
                    "qbittorrent/Films",
                    False,
                    VALID_HASH,
                    "source",
                    metrics=metrics,
                    bucket="source:parent",
                )
                snapshot = stats.snapshot()
            result: dict = {}
            _attach_timing_aggregates(result, metrics, physical_snapshot=snapshot)
            return error, snapshot, result

        metrics_a: dict = {"rcloneCalls": []}
        metrics_b: dict = {"rcloneCalls": []}
        task_a = asyncio.create_task(run_scoped(metrics_a))
        await asyncio.sleep(0.05)  # A registers as leader first
        task_b = asyncio.create_task(run_scoped(metrics_b))
        (error_a, snap_a, result_a), (error_b, snap_b, result_b) = await asyncio.gather(
            task_a, task_b
        )
        self.assertIsNone(error_a)
        self.assertIsNone(error_b)
        self.assertEqual(len(inner_calls), 1)  # one physical network call
        # Leader: physical=logical=1, coalesced=0.
        self.assertEqual(result_a["rclonePhysicalCalls"], 1)
        self.assertEqual(result_a["rcloneLogicalCalls"], 1)
        self.assertEqual(snap_a["rcloneCoalescedCalls"], 0)
        self.assertGreaterEqual(result_a["rclonePhysicalSeconds"], 0.25)
        # Follower: physical=0, logical=1, coalesced=1, no physical seconds.
        self.assertEqual(result_b["rclonePhysicalCalls"], 0)
        self.assertEqual(result_b["rcloneLogicalCalls"], 1)
        self.assertEqual(snap_b["rcloneCoalescedCalls"], 1)
        self.assertEqual(result_b["rclonePhysicalSeconds"], 0.0)
        self.assertGreaterEqual(snap_b["rcloneFollowerWaitSeconds"], 0.15)
        self.assertAlmostEqual(
            result_b["rcloneFollowerWaitSeconds"],
            snap_b["rcloneFollowerWaitSeconds"],
            delta=0.002,
        )
        # Totals across both workflows.
        self.assertEqual(
            result_a["rclonePhysicalCalls"] + result_b["rclonePhysicalCalls"], 1
        )
        self.assertEqual(
            result_a["rcloneLogicalCalls"] + result_b["rcloneLogicalCalls"], 2
        )

    async def test_rclone_coalesced_error_counts_follower(self):
        _qbit, manager = self.build_manager()
        from torrent_panel.services.request_stats import request_stats_scope

        inner_calls: list[dict] = []

        async def failing_inner(**kwargs):
            inner_calls.append(kwargs)
            await asyncio.sleep(0.1)
            raise RuntimeError("boom")

        manager._refresh_rclone_inner = failing_inner

        async def run_scoped():
            with request_stats_scope() as stats:
                with self.assertRaises(Exception):
                    await manager.refresh_rclone(dirs=["qbittorrent/Films"])
                return stats.snapshot()

        task_a = asyncio.create_task(run_scoped())
        await asyncio.sleep(0.03)
        task_b = asyncio.create_task(run_scoped())
        snap_a, snap_b = await asyncio.gather(task_a, task_b)
        self.assertEqual(len(inner_calls), 1)
        self.assertEqual(snap_a["rclone"]["rc"]["calls"], 1)
        self.assertEqual(snap_a["rcloneCoalescedCalls"], 0)
        self.assertNotIn("rc", snap_b["rclone"])
        self.assertEqual(snap_b["rcloneCoalescedCalls"], 1)
        self.assertGreaterEqual(snap_b["rcloneFollowerWaitSeconds"], 0.03)


if __name__ == "__main__":
    unittest.main()
