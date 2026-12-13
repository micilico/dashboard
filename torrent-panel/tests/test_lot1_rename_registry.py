"""LOT 1 instrumentation tests: rename metrics + parallel stage segments.

Measurement only: ``_wait_for_rename`` stats, ``_apply_renames`` metrics,
``apply_organization_plan`` renameMetrics, and ProcessingProgressRegistry
parallel-safe stageDurations / started_monotonic.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.qbittorrent import QbitError  # noqa: E402
from torrent_panel.services import organizer  # noqa: E402
from torrent_panel.services import processing_progress  # noqa: E402
from torrent_panel.services.processing_progress import ProcessingProgressRegistry  # noqa: E402

VALID_HASH = "a" * 40


class SnapshotQbit:
    """files() returns successive snapshots (last one sticks)."""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.calls = 0

    async def files(self, torrent_hash):
        self.calls += 1
        index = min(self.calls - 1, len(self.snapshots) - 1)
        return [dict(item) for item in self.snapshots[index]]


class FakeQbit:
    """Minimal qBittorrent fake recording rename posts.

    lag_by_polls=None: a rename is "projected" on the next files() call —
    the destination path already appears alongside the old path, so the
    expected set computed from the prefetch payload is already a subset of
    the current paths (an immediate confirmation, no poll / sleep).

    lag_by_polls=N: a rename stays invisible for N files() fetches after
    the post (the wait's prefetch included), then becomes visible, so the
    wait performs exactly N polls (sleeps) before confirming.
    """

    def __init__(self, paths, *, lag_by_polls=None, fail_rename=False):
        self._visible = list(paths)
        self._lag_by_polls = lag_by_polls
        self._fail_rename = fail_rename
        self._pending = None
        self._fetches_since_rename = 0
        self.files_calls = 0
        self.rename_calls = []
        self.pause_calls = []
        self.location_calls = []
        self._state = "uploading"

    def _apply_pending(self):
        kind, old_path, new_path = self._pending
        self._pending = None
        self._fetches_since_rename = 0
        if kind == "folder":
            self._visible = [
                new_path + path[len(old_path):]
                if path == old_path or path.startswith(old_path + "/")
                else path
                for path in self._visible
            ]
        else:
            self._visible = [new_path if path == old_path else path for path in self._visible]

    async def files(self, torrent_hash):
        self.files_calls += 1
        if self._pending is not None and self._lag_by_polls is not None:
            self._fetches_since_rename += 1
            if self._fetches_since_rename > self._lag_by_polls:
                self._apply_pending()
        return [{"name": path, "size": 1} for path in self._visible]

    async def rename_file(self, torrent_hash, old_path, new_path):
        self.rename_calls.append(("file", old_path, new_path))
        if self._fail_rename:
            raise QbitError(409, "Renommage qBittorrent refusé.")
        if self._lag_by_polls is None:
            if new_path not in self._visible:
                self._visible.append(new_path)
        else:
            self._pending = ("file", old_path, new_path)
            self._fetches_since_rename = 0

    async def rename_folder(self, torrent_hash, old_path, new_path):
        self.rename_calls.append(("folder", old_path, new_path))
        if self._fail_rename:
            raise QbitError(409, "Renommage qBittorrent refusé.")
        if self._lag_by_polls is None:
            additions = [
                new_path + path[len(old_path):]
                for path in list(self._visible)
                if path == old_path or path.startswith(old_path + "/")
            ]
            for addition in additions:
                if addition not in self._visible:
                    self._visible.append(addition)
        else:
            self._pending = ("folder", old_path, new_path)
            self._fetches_since_rename = 0

    async def pause_many(self, hashes):
        self.pause_calls.append(list(hashes))
        self._state = "stoppedUP"

    async def torrents(self):
        return [{"hash": VALID_HASH, "state": self._state}]

    async def set_location_many(self, hashes, location):
        self.location_calls.append((list(hashes), location))


class WaitForRenameStatsTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_when_prefetch_already_projected(self):
        # Prefetch payload already contains the projected destination
        # alongside the old path: expected <= current on the first check.
        qbit = SnapshotQbit([[{"name": "A.mkv"}, {"name": "B.mkv"}]])
        stats = await organizer._wait_for_rename(
            qbit, VALID_HASH, "file", "A.mkv", "B.mkv", timeout_seconds=1.0
        )
        self.assertEqual(stats["outcome"], "prefetch")
        self.assertTrue(stats["immediate"])
        self.assertEqual(stats["polls"], 0)
        self.assertEqual(stats["filesCalls"], 1)
        self.assertEqual(stats["sleepSeconds"], 0.0)
        self.assertGreaterEqual(stats["waitSeconds"], 0.0)

    async def test_two_polls_sleep_sum(self):
        qbit = SnapshotQbit([
            [{"name": "A.mkv"}],  # prefetch: stale
            [{"name": "A.mkv"}],  # poll 1 fetch: still stale
            [{"name": "B.mkv"}],  # poll 2 fetch: confirmed
        ])
        stats = await organizer._wait_for_rename(
            qbit, VALID_HASH, "file", "A.mkv", "B.mkv", timeout_seconds=2.0
        )
        self.assertEqual(stats["outcome"], "confirmed")
        self.assertFalse(stats["immediate"])
        self.assertEqual(stats["polls"], 2)
        self.assertEqual(stats["filesCalls"], 3)
        self.assertEqual(stats["sleepSeconds"], 0.02 + 0.05)
        self.assertGreaterEqual(stats["waitSeconds"], stats["sleepSeconds"])

    async def test_timeout_required_false(self):
        qbit = SnapshotQbit([[{"name": "A.mkv"}]])
        stats = await organizer._wait_for_rename(
            qbit, VALID_HASH, "file", "A.mkv", "B.mkv",
            timeout_seconds=0.05, required=False,
        )
        self.assertEqual(stats["outcome"], "timeout")
        self.assertFalse(stats["immediate"])
        self.assertGreaterEqual(stats["polls"], 1)
        self.assertGreaterEqual(stats["filesCalls"], 2)

    async def test_files_not_callable(self):
        stats = await organizer._wait_for_rename(
            SimpleNamespace(files=None), VALID_HASH, "file", "A.mkv", "B.mkv"
        )
        self.assertEqual(stats["outcome"], "unavailable")
        self.assertEqual(stats["filesCalls"], 0)
        self.assertEqual(stats["polls"], 0)
        self.assertFalse(stats["immediate"])
        self.assertEqual(stats["sleepSeconds"], 0.0)

    async def test_prefetch_error(self):
        class ErrorQbit:
            async def files(self, torrent_hash):
                raise QbitError(502, "indisponible")

        stats = await organizer._wait_for_rename(
            ErrorQbit(), VALID_HASH, "file", "A.mkv", "B.mkv"
        )
        self.assertEqual(stats["outcome"], "prefetch_error")
        self.assertEqual(stats["filesCalls"], 1)
        self.assertFalse(stats["immediate"])

    async def test_no_expected(self):
        qbit = SnapshotQbit([[{"name": "X.mkv"}]])
        stats = await organizer._wait_for_rename(
            qbit, VALID_HASH, "file", "A.mkv", "B.mkv"
        )
        self.assertEqual(stats["outcome"], "no_expected")
        self.assertEqual(stats["filesCalls"], 1)
        self.assertEqual(stats["polls"], 0)
        self.assertFalse(stats["immediate"])


class ApplyRenamesMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_file_ops_confirm_on_prefetch(self):
        qbit = FakeQbit(["a.mkv", "b.mkv", "c.mkv"])  # projected / immediate
        operations = [
            {"oldPath": "a.mkv", "newPath": "a2.mkv"},
            {"oldPath": "b.mkv", "newPath": "b2.mkv"},
            {"oldPath": "c.mkv", "newPath": "c2.mkv"},
        ]
        metrics: dict = {}
        renamed = await organizer._apply_renames(qbit, VALID_HASH, operations, [], metrics)
        self.assertEqual(len(renamed), 3)
        self.assertEqual(metrics["postsAttempted"], 3)
        self.assertEqual(metrics["postsSucceeded"], 3)
        # 1 initial _apply fetch + 3 wait prefetches (no poll refetch).
        self.assertEqual(metrics["filesCalls"], 4)
        self.assertEqual(qbit.files_calls, 4)
        self.assertEqual(metrics["immediateConfirmations"], 3)
        self.assertEqual(metrics["extraPolls"], 0)
        self.assertEqual(metrics["fileOps"], 3)
        self.assertEqual(metrics["folderOps"], 0)
        self.assertEqual(metrics["tempOps"], 0)
        self.assertEqual(metrics["sleepSeconds"], 0.0)
        self.assertGreaterEqual(metrics["postSeconds"], 0.0)
        self.assertGreaterEqual(metrics["waitSeconds"], 0.0)

    async def test_lagged_fake_one_extra_fetch_per_op(self):
        qbit = FakeQbit(["a.mkv", "b.mkv", "c.mkv"], lag_by_polls=1)
        operations = [
            {"oldPath": "a.mkv", "newPath": "a2.mkv"},
            {"oldPath": "b.mkv", "newPath": "b2.mkv"},
            {"oldPath": "c.mkv", "newPath": "c2.mkv"},
        ]
        metrics: dict = {}
        await organizer._apply_renames(qbit, VALID_HASH, operations, [], metrics)
        self.assertEqual(metrics["postsSucceeded"], 3)
        self.assertEqual(metrics["extraPolls"], 3)
        # One fast-confirmation sleep (0.02) per op.
        self.assertAlmostEqual(metrics["sleepSeconds"], 0.06)
        # 1 initial + per op: prefetch + 1 poll fetch.
        self.assertEqual(metrics["filesCalls"], 7)
        self.assertEqual(metrics["immediateConfirmations"], 0)

    async def test_folder_op_counts(self):
        qbit = FakeQbit(["Old/movie.mkv"])
        operations = [{"type": "folder", "oldPath": "Old", "newPath": "New"}]
        metrics: dict = {}
        renamed = await organizer._apply_renames(qbit, VALID_HASH, operations, [], metrics)
        self.assertEqual(renamed, [("folder", "New", "Old")])
        self.assertEqual(metrics["folderOps"], 1)
        self.assertEqual(metrics["fileOps"], 0)
        self.assertEqual(metrics["tempOps"], 0)
        self.assertEqual(metrics["postsAttempted"], 1)
        self.assertEqual(metrics["postsSucceeded"], 1)

    async def test_swap_uses_staged_path(self):
        qbit = FakeQbit(["A.mkv", "B.mkv"])
        operations = [
            {"oldPath": "A.mkv", "newPath": "B.mkv"},
            {"oldPath": "B.mkv", "newPath": "A.mkv"},
        ]
        metrics: dict = {}
        renamed = await organizer._apply_renames(qbit, VALID_HASH, operations, [], metrics)
        self.assertGreaterEqual(metrics["tempOps"], 1)
        self.assertEqual(metrics["tempOps"], 2)
        self.assertEqual(metrics["postsAttempted"], 2 * len(operations))
        self.assertEqual(metrics["postsSucceeded"], 2 * len(operations))
        self.assertEqual(
            renamed,
            [("file", "B.mkv", "A.mkv"), ("file", "A.mkv", "B.mkv")],
        )


class ApplyOrganizationPlanMetricsTests(unittest.IsolatedAsyncioTestCase):
    def _plan(self):
        return {
            "entries": [
                {
                    "hash": VALID_HASH,
                    "name": "Dune",
                    "currentPath": "/downloads",
                    "targetPath": "/downloads/Films",
                    "operations": [
                        {"oldPath": "Dune.mkv", "newPath": "Dune (2021)/Dune.mkv"}
                    ],
                }
            ],
            "warnings": [],
        }

    async def test_success_result_contains_rename_metrics_with_pause_keys(self):
        qbit = FakeQbit(["Dune.mkv"])
        result = await organizer.apply_organization_plan(qbit, self._plan())
        self.assertEqual(result["organized"], 1)
        item = result["results"][0]
        self.assertTrue(item["success"])
        metrics = item["renameMetrics"]
        self.assertIn("pausePostSeconds", metrics)
        self.assertIn("pauseWaitSeconds", metrics)
        self.assertGreaterEqual(metrics["pausePostSeconds"], 0.0)
        self.assertGreaterEqual(metrics["pauseWaitSeconds"], 0.0)
        self.assertEqual(metrics["fileOps"], 1)
        self.assertEqual(metrics["postsSucceeded"], 1)
        self.assertEqual(qbit.pause_calls, [[VALID_HASH]])

    async def test_failure_result_contains_rename_metrics(self):
        qbit = FakeQbit(["Dune.mkv"], fail_rename=True)
        result = await organizer.apply_organization_plan(qbit, self._plan())
        self.assertEqual(result["failed"], 1)
        item = result["results"][0]
        self.assertFalse(item["success"])
        metrics = item["renameMetrics"]
        self.assertIn("pausePostSeconds", metrics)
        self.assertIn("pauseWaitSeconds", metrics)
        self.assertEqual(metrics["postsAttempted"], 1)
        self.assertEqual(metrics["postsSucceeded"], 0)


class ProcessingRegistryParallelTests(unittest.TestCase):
    def test_parallel_segments_preserved_across_branch_publish(self):
        clock = [1000.0]
        registry = ProcessingProgressRegistry()
        with mock.patch.object(
            processing_progress.time, "monotonic", lambda: clock[0]
        ):
            registry.publish(
                VALID_HASH,
                "resuming",
                active_stages=["resuming", "refreshing_destination"],
            )
            clock[0] += 10.0
            # Branch emits its own primary stage without active_stages:
            # parallelism must be preserved, segments must not reset/close.
            record = registry.publish(VALID_HASH, "refreshing_destination")
            self.assertEqual(
                record["activeStages"], ["resuming", "refreshing_destination"]
            )
            clock[0] += 20.0
            record = registry.publish(VALID_HASH, "completed")

        self.assertEqual(record["stage"], "completed")
        self.assertEqual(record["activeStages"], [])
        self.assertAlmostEqual(record["stageDurations"]["resuming"], 30.0)
        self.assertAlmostEqual(
            record["stageDurations"]["refreshing_destination"], 30.0
        )

    def test_sequential_publish_still_closes_previous_stage(self):
        clock = [5000.0]
        registry = ProcessingProgressRegistry()
        with mock.patch.object(
            processing_progress.time, "monotonic", lambda: clock[0]
        ):
            registry.publish(VALID_HASH, "inventory")
            clock[0] += 5.0
            record = registry.publish(VALID_HASH, "analyzing")
            self.assertEqual(record["activeStages"], ["analyzing"])
            self.assertAlmostEqual(record["stageDurations"]["inventory"], 5.0)
            # Same-stage republish does not reset the segment.
            clock[0] += 7.0
            registry.publish(VALID_HASH, "analyzing")
            clock[0] += 3.0
            record = registry.publish(VALID_HASH, "completed")

        self.assertEqual(record["activeStages"], [])
        self.assertAlmostEqual(record["stageDurations"]["inventory"], 5.0)
        self.assertAlmostEqual(record["stageDurations"]["analyzing"], 10.0)

    def test_refresh_finishes_first_closes_its_segment_only(self):
        clock = [2000.0]
        registry = ProcessingProgressRegistry()
        with mock.patch.object(
            processing_progress.time, "monotonic", lambda: clock[0]
        ):
            registry.publish(
                VALID_HASH,
                "resuming",
                active_stages=["resuming", "refreshing_destination"],
            )
            clock[0] += 10.0
            registry.publish(VALID_HASH, "refreshing_destination")
            clock[0] += 5.0
            # Refresh completes first: close only its segment, keep resuming.
            record = registry.publish(
                VALID_HASH,
                "refreshing_destination",
                active_stages=["resuming"],
            )
            self.assertEqual(record["activeStages"], ["resuming"])
            self.assertAlmostEqual(
                record["stageDurations"]["refreshing_destination"], 15.0
            )
            clock[0] += 25.0
            record = registry.publish(VALID_HASH, "completed")
        self.assertEqual(record["activeStages"], [])
        self.assertAlmostEqual(record["stageDurations"]["resuming"], 40.0)
        self.assertAlmostEqual(
            record["stageDurations"]["refreshing_destination"], 15.0
        )

    def test_resume_finishes_first_closes_its_segment_only(self):
        clock = [3000.0]
        registry = ProcessingProgressRegistry()
        with mock.patch.object(
            processing_progress.time, "monotonic", lambda: clock[0]
        ):
            registry.publish(
                VALID_HASH,
                "resuming",
                active_stages=["resuming", "refreshing_destination"],
            )
            clock[0] += 10.0
            # Resume confirms first: close only resuming, keep refreshing.
            record = registry.publish(
                VALID_HASH,
                "refreshing_destination",
                active_stages=["refreshing_destination"],
            )
            self.assertEqual(record["activeStages"], ["refreshing_destination"])
            self.assertAlmostEqual(record["stageDurations"]["resuming"], 10.0)
            clock[0] += 30.0
            record = registry.publish(VALID_HASH, "completed")
        self.assertEqual(record["activeStages"], [])
        self.assertAlmostEqual(record["stageDurations"]["resuming"], 10.0)
        self.assertAlmostEqual(
            record["stageDurations"]["refreshing_destination"], 40.0
        )

    def test_started_monotonic(self):
        clock = [7000.0]
        registry = ProcessingProgressRegistry()
        self.assertIsNone(registry.started_monotonic(VALID_HASH))
        with mock.patch.object(
            processing_progress.time, "monotonic", lambda: clock[0]
        ):
            record = registry.publish(VALID_HASH, "queued")
            started = registry.started_monotonic(VALID_HASH)
        self.assertEqual(started, 7000.0)
        self.assertIsInstance(started, float)
        # Hash lookup is case-insensitive like get().
        self.assertEqual(registry.started_monotonic(VALID_HASH.upper()), 7000.0)
        self.assertIsNone(registry.started_monotonic("b" * 40))
        # Private monotonic fields never leak into the public payload.
        self.assertNotIn("_startedMono", record)
        self.assertNotIn("_activeStageStartedMono", record)
        self.assertNotIn("_stageStartedMono", record)


if __name__ == "__main__":
    unittest.main()
