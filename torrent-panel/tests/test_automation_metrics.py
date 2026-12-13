"""Lots 4-5 backend tests: summary, persistent metrics, workflow wiring."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from test_processing_view import HASH, build_manager, entry_with  # noqa: E402
from torrent_panel.config import AUTOMATION_METRICS_RETENTION_DAYS, AUTOMATION_METRICS_STATE_PATH  # noqa: E402
from torrent_panel.services.automation_metrics import AutomationMetricsStore, metric_from_entry  # noqa: E402
from torrent_panel.services.media_automation import build_media_automation_config  # noqa: E402


def make_entry(manager, *, name="Movie", state="completed", when=None, hash_value=None, **organize):
    entry = entry_with(manager, name=name, torrent_hash=hash_value or HASH, state=state)
    stamp = when or datetime.now(UTC).isoformat()
    entry["updatedAt"] = stamp
    entry["completedAt"] = stamp
    entry["organize"] = {
        "status": "success",
        "result": "ok",
        "organizeStatus": "organized",
        "detectionToSeedSeconds": 4.0,
        "timeToSeedSeconds": 3.0,
        "pausedDurationSeconds": 1.0,
        "pausedDurationComplete": True,
        "organizationDurationSeconds": 2.0,
        "totalDurationSeconds": 2.0,
        "refreshDurationSeconds": 1.5,
        "renameMetrics": {"postSeconds": 0.7, "waitSeconds": 0.3, "sleepSeconds": 0.25, "pausePostSeconds": 0.2, "pauseWaitSeconds": 0.1},
        **organize,
    }
    entry["rclone"] = {"status": "success", "result": "ok", "attempts": 2}
    entry["processing"] = {
        "stage": "completed",
        "status": "completed",
        "durationSeconds": 5.0,
        "startedAt": stamp,
        "finishedAt": stamp,
        "stageDurations": {},
        "events": [],
    }
    return entry


class AutomationMetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_effective_config_carries_metrics_path_and_retention(self) -> None:
        config = build_media_automation_config()
        self.assertEqual(config.automation_metrics_path, AUTOMATION_METRICS_STATE_PATH)
        self.assertEqual(config.automation_metrics_retention_days, AUTOMATION_METRICS_RETENTION_DAYS)

    def test_metric_projection_distinguishes_detection_and_time_to_seed(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        record = metric_from_entry(make_entry(manager))
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["beforeSeedSeconds"], 4.0)
        self.assertEqual(record["timeToSeedSeconds"], 3.0)
        self.assertEqual(record["renameSeconds"], 1.0)  # post 0.7 + wait 0.3, sleep not doubled
        self.assertEqual(record["pauseSeconds"], 0.3)
        self.assertEqual(record["attempts"], 2)

    def test_rename_seconds_prefers_stage_then_post_plus_wait(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        entry = make_entry(manager)
        entry["processing"]["stageDurations"] = {"renaming": 2.25, "refreshing_source": 0.5, "refreshing_destination": 0.75}
        record = metric_from_entry(entry)
        assert record is not None
        self.assertEqual(record["renameSeconds"], 2.25)
        # Without a renaming stage, components are summed once and rclone
        # keys match the registry stage names exactly.
        entry["processing"]["stageDurations"] = {"refreshing_source": 0.5, "refreshing_destination": 0.75}
        entry["organize"].pop("refreshDurationSeconds", None)
        record = metric_from_entry(entry)
        assert record is not None
        self.assertEqual(record["renameSeconds"], 1.0)
        self.assertEqual(record["refreshSeconds"], 1.25)

    def test_seed_dedupe_retry_and_retention(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        now = datetime.now(UTC)
        entries = [
            make_entry(manager, name=f"T{index}", when=(now - timedelta(days=index)).isoformat(), hash_value=f"{index + 1:040x}")
            for index in range(15)
        ]
        store = AutomationMetricsStore(self.tmp / "metrics.json")
        store.observe_entries(entries, seed=True)
        store.observe_entries(entries, seed=True)
        snapshot = store.snapshot(now=now)
        self.assertEqual(snapshot["coverage"]["totalRecords"], 15)
        self.assertTrue(snapshot["coverage"]["seededFromHistory"])
        self.assertEqual(snapshot["windows"]["30d"]["sampleCount"], 15)
        retried = dict(entries[0])
        retried["state"] = "failed"
        store.record_entry(retried)
        store.record_entry(retried)
        snapshot = store.snapshot(now=now)
        self.assertEqual(snapshot["coverage"]["totalRecords"], 15)
        self.assertEqual(snapshot["windows"]["24h"]["failed"], 1)
        persisted = json.loads((self.tmp / "metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted["records"]), 15)

    def test_window_boundary_median_and_p95(self) -> None:
        store = AutomationMetricsStore(self.tmp / "metrics.json")
        now = datetime(2026, 1, 10, 12, tzinfo=UTC)
        entries = []
        for index, age_hours in enumerate((0, 1, 2, 24)):
            stamp = (now - timedelta(hours=age_hours)).isoformat()
            entries.append({
                "id": f"b{index}", "state": "completed", "updatedAt": stamp, "completedAt": stamp,
                "organize": {"organizationDurationSeconds": float(index + 1)},
                "processing": {"durationSeconds": float(index + 1)},
            })
        store.observe_entries(entries)
        window = store.snapshot(now=now)["windows"]["24h"]
        # Exactly-24h-old record is included (inclusive lower boundary).
        self.assertEqual(window["sampleCount"], 4)
        total = window["metrics"]["totalSeconds"]
        self.assertEqual(total["medianSeconds"], 2.5)
        self.assertEqual(total["p95Seconds"], 4.0)
        self.assertEqual(total["maxSeconds"], 4.0)

    def test_snapshot_fingerprint_stable_and_prune_persisted(self) -> None:
        from torrent_panel.services.live import _stable_fingerprint

        now = datetime.now(UTC)
        store = AutomationMetricsStore(self.tmp / "metrics.json")
        old_entries = [
            {
                "id": f"old{index}", "state": "completed",
                "updatedAt": (now - timedelta(days=100 - index)).isoformat(),
                "completedAt": (now - timedelta(days=100 - index)).isoformat(),
                "organize": {}, "processing": {"durationSeconds": 1.0},
            }
            for index in range(2)
        ]
        store.observe_entries(old_entries)
        first = store.snapshot(now=now)
        self.assertEqual(first["coverage"]["totalRecords"], 0)
        persisted = json.loads((self.tmp / "metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["records"], [], "snapshot prune must be persisted")
        # Fingerprint of unchanged payloads one second apart must be equal:
        # aligned buckets + stripped sliding bounds (stats SSE stays quiet).
        store.observe_entries([{
            "id": "fresh", "state": "completed", "updatedAt": now.isoformat(),
            "completedAt": now.isoformat(), "organize": {}, "processing": {"durationSeconds": 2.0},
        }])
        snap_a = store.snapshot(now=now)
        snap_b = store.snapshot(now=now + timedelta(seconds=1))
        self.assertEqual(
            _stable_fingerprint({"automationPerformance": snap_a}),
            _stable_fingerprint({"automationPerformance": snap_b}),
        )

    def test_zero_absent_incomplete_pause_and_success_rate_excludes_skipped(self) -> None:
        store = AutomationMetricsStore(self.tmp / "metrics.json")
        now = datetime(2026, 1, 10, 12, tzinfo=UTC)
        stamp = now.isoformat()
        zero = {
            "id": "zero", "state": "completed", "updatedAt": stamp, "completedAt": stamp,
            "organize": {"detectionToSeedSeconds": 0.0, "timeToSeedSeconds": 0.0, "pausedDurationSeconds": 0.0, "pausedDurationComplete": True, "organizationDurationSeconds": 0.0, "refreshDurationSeconds": 0.0},
            "rclone": {"attempts": 0},
            "processing": {"durationSeconds": 0.0},
        }
        incomplete_pause = dict(zero)
        incomplete_pause["id"] = "incomplete"
        incomplete_pause["organize"] = {**zero["organize"], "pausedDurationSeconds": 9.0, "pausedDurationComplete": False}
        legacy = {"id": "legacy", "state": "skipped", "updatedAt": stamp, "completedAt": stamp, "organize": {}, "processing": {}}
        # A skipped *entry state* is not a terminal metric state in this
        # store; use a completed entry whose organize was skipped instead
        # for the success-rate denominator check below.
        skipped_organize = dict(zero)
        skipped_organize["id"] = "skipped-org"
        skipped_organize["organize"] = {**zero["organize"], "organizeStatus": "skipped"}
        store.observe_entries([zero, incomplete_pause, legacy, skipped_organize])
        window = store.snapshot(now=now)["windows"]["24h"]
        self.assertEqual(window["sampleCount"], 3)
        self.assertEqual(window["metrics"]["totalSeconds"]["count"], 3)
        self.assertEqual(window["metrics"]["pausedSeconds"]["count"], 2)
        self.assertEqual(window["metrics"]["pausedSeconds"]["medianSeconds"], 0.0)
        self.assertEqual(window["successRate"], 1.0)

    def test_summary_provisional_link_uses_id_param(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        manager._processing.publish(HASH, "queued", name="Provisional")
        summary = manager.processing_summary()
        self.assertEqual(summary["activeCount"], 1)
        self.assertEqual(len(summary["items"]), 1)
        self.assertIn("?id=", summary["items"][0]["url"])
        self.assertNotIn("?runId=", summary["items"][0]["url"])

    def test_close_persists_metric_and_retry_updates_same_record(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        entry = make_entry(manager)
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "completed")
        manager._close_processing_records([entry])
        persisted = json.loads((self.tmp / "automation-metrics-state.json").read_text(encoding="utf-8"))
        self.assertEqual([record["entryId"] for record in persisted["records"]], [entry["id"]])
        entry["state"] = "failed"
        manager._automation_metrics.record_entry(entry)
        persisted = json.loads((self.tmp / "automation-metrics-state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted["records"]), 1)
        self.assertEqual(persisted["records"][0]["state"], "failed")

    def test_error_close_records_metric(self) -> None:
        _qbit, manager = build_manager(self.tmp)
        entry = make_entry(manager, state="failed")
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "failed", reason="boom")
        manager._close_processing_records([entry])
        window = manager.automation_performance()["windows"]["24h"]
        self.assertEqual(window["failed"], 1)
        self.assertEqual(window["successRate"], 0.0)


class WorkflowIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_workflow_persists_metric_without_upstream_in_summary(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        _qbit, manager = build_manager(tmp)
        manager._pending_torrents[HASH] = {
            "hash": HASH, "name": "Movie", "progress": 1, "completionOn": 10,
            "category": "films", "savePath": "/downloads", "state": "uploading",
        }
        manager._pending_hashes = {HASH}
        # Refresh/mount/Jellyfin are exercised through the manager fakes in
        # the backend suite; here a terminal close after a real batch-shaped
        # entry proves the metric file is written on the workflow path.
        entries = await manager.process_pending_batch()
        self.assertEqual(len(entries), 1)
        persisted = json.loads((tmp / "automation-metrics-state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted["records"]), 1)
        summary = manager.processing_summary()
        self.assertEqual(summary["totalCount"], 1)

    async def test_jellyfin_only_retry_recopies_measures_and_records_metric(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        _qbit, manager = build_manager(tmp)
        entry = make_entry(manager)
        entry["retry"] = {"full": False, "jellyfin": True}
        entry["jellyfin"] = {"status": "failed", "result": "boom", "library": ""}
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "completed")
        manager._close_processing_records([entry])
        calls = []
        original = manager._automation_metrics.record_entry

        def counting_record(e):
            calls.append(e["id"])
            return original(e)

        manager._automation_metrics.record_entry = counting_record  # type: ignore[method-assign]

        async def fake_scan(_ids):
            return {"scope": "global"}

        manager.trigger_jellyfin_scan = fake_scan  # type: ignore[method-assign]
        retried = await manager.retry(entry["id"], "jellyfin")
        self.assertEqual(retried["state"], "completed")
        self.assertGreaterEqual(len(calls), 1, "jellyfin-only retry must record a fresh metric")
        self.assertEqual(manager._automation_metrics._records[entry["id"]]["state"], "completed")


class StatsIsolationTests(unittest.TestCase):
    def test_dashboard_summary_survives_projection_failure(self) -> None:
        from unittest.mock import MagicMock
        from torrent_panel.services.monitoring import _processing_summary_snapshot

        fake_app = MagicMock()
        fake_app.state.media_automation.processing_summary.side_effect = RuntimeError("boom")
        self.assertEqual(_processing_summary_snapshot(fake_app), {})

    def test_stats_snapshot_survives_automation_failure(self) -> None:
        # A failing automation_performance must not break core stats.
        from unittest.mock import MagicMock
        from torrent_panel.services.monitoring import _automation_performance_snapshot
        fake_app = MagicMock()
        fake_app.state.media_automation.automation_performance.side_effect = RuntimeError("boom")
        result = _automation_performance_snapshot(fake_app)
        self.assertEqual(result["windows"], {})
        self.assertEqual(result["coverage"], {})

    def test_empty_history_windows_present(self) -> None:
        store = AutomationMetricsStore(Path(tempfile.mkdtemp()) / "m.json")
        snap = store.snapshot(now=datetime(2026, 1, 10, 12, tzinfo=UTC))
        for key in ("24h", "7d", "30d"):
            win = snap["windows"][key]
            self.assertEqual(win["sampleCount"], 0)
            self.assertIsNone(win["successRate"])
            self.assertTrue(win["series"])
            self.assertTrue(all(s["beforeSeedSeconds"] is None for s in win["series"]))


if __name__ == "__main__":
    unittest.main()
