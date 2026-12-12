"""Lot 4 (§18-19 minimal): cumulative stage durations, activeStages, stageStartedAt."""

import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.services import processing_progress as pp  # noqa: E402
from torrent_panel.services.processing_progress import ProcessingProgressRegistry  # noqa: E402

HASH = "a" * 40


class ProcessingProgressPerfTests(unittest.TestCase):
    def test_stage_durations_accumulate_across_repeated_visits(self):
        clock = {"now": 100.0}
        registry = ProcessingProgressRegistry()
        with mock.patch.object(pp.time, "monotonic", lambda: clock["now"]):
            registry.publish(HASH, "queued")
            clock["now"] = 102.0
            registry.publish(HASH, "refreshing_source")
            clock["now"] = 107.0
            registry.publish(HASH, "inventory")
            clock["now"] = 110.0
            registry.publish(HASH, "refreshing_source")
            clock["now"] = 118.0
            record = registry.publish(HASH, "analyzing")

        self.assertIsNotNone(record)
        durations = record["stageDurations"]
        # refreshing_source ran 102->107 (5s) then again 110->118 (8s).
        self.assertEqual(durations["refreshing_source"], 13.0)
        self.assertGreater(durations["refreshing_source"], 5.0)
        self.assertGreater(durations["refreshing_source"], 8.0)
        self.assertEqual(durations["queued"], 2.0)
        self.assertEqual(durations["inventory"], 3.0)
        # The visited-stages list stays deduplicated despite the second visit.
        self.assertEqual(
            record["stages"],
            ["queued", "refreshing_source", "inventory", "analyzing"],
        )
        self.assertEqual(record["activeStages"], ["analyzing"])

    def test_stage_started_at_present_and_resets_on_stage_change(self):
        clock = {"now": 0.0}
        base = datetime(2026, 1, 1, tzinfo=UTC)

        def fake_iso() -> str:
            return (base + timedelta(seconds=clock["now"])).isoformat()

        registry = ProcessingProgressRegistry()
        with (
            mock.patch.object(pp.time, "monotonic", lambda: clock["now"]),
            mock.patch.object(pp, "_now_iso", fake_iso),
        ):
            record = registry.publish(HASH, "queued")
            self.assertEqual(record["stageStartedAt"], base.isoformat())
            self.assertEqual(record["startedAt"], base.isoformat())

            clock["now"] = 42.0
            record = registry.publish(HASH, "inventory")
            self.assertEqual(
                record["stageStartedAt"], (base + timedelta(seconds=42)).isoformat()
            )
            # startedAt is the record origin and does not move.
            self.assertEqual(record["startedAt"], base.isoformat())

            # Same-stage republish does not reset the stage start.
            clock["now"] = 99.0
            record = registry.publish(HASH, "inventory")
            self.assertEqual(
                record["stageStartedAt"], (base + timedelta(seconds=42)).isoformat()
            )

    def test_active_stages_kwarg_is_filtered_deduped_and_capped(self):
        registry = ProcessingProgressRegistry()
        record = registry.publish(
            HASH,
            "inventory",
            active_stages=[
                "refreshing_source",
                "unknown_stage",
                "completed",
                "inventory",
                "refreshing_source",
                "",
                None,
                "moving",
                "verifying",
                "rechecking",
            ],
        )
        self.assertIsNotNone(record)
        self.assertEqual(record["stage"], "inventory")
        self.assertEqual(record["status"], "active")
        self.assertEqual(
            record["activeStages"],
            ["refreshing_source", "inventory", "moving", "verifying"],
        )

    def test_active_stages_default_is_primary_stage(self):
        registry = ProcessingProgressRegistry()
        record = registry.publish(HASH, "queued")
        self.assertEqual(record["activeStages"], ["queued"])
        record = registry.publish(HASH, "moving")
        self.assertEqual(record["activeStages"], ["moving"])

    def test_terminal_clears_active_stages(self):
        registry = ProcessingProgressRegistry()
        registry.publish(HASH, "moving", active_stages=["moving", "verifying"])
        self.assertEqual(registry.get(HASH)["activeStages"], ["moving", "verifying"])

        record = registry.publish(
            HASH, "completed", active_stages=["moving", "verifying"]
        )
        self.assertIsNotNone(record)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["activeStages"], [])
        self.assertEqual(registry.get(HASH)["activeStages"], [])
        self.assertIn("stageStartedAt", record)
        self.assertIsNotNone(datetime.fromisoformat(record["stageStartedAt"]))


if __name__ == "__main__":
    unittest.main()
