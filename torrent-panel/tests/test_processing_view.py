"""Traitements page (PLAN_OPENCODE_VISIBILITE lots 1-3): public projection,
category mapping, run identity/events, retention direction, restart handling.

All fixtures are synthetic; no real qBittorrent/rclone/Jellyfin service is
contacted (the fake clients below never perform I/O).
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from torrent_panel.services import processing_progress as pp  # noqa: E402
from torrent_panel.services.live import build_live_hub, parse_topics  # noqa: E402
from torrent_panel.services.media_automation import (  # noqa: E402
    MediaAutomationConfig,
    MediaAutomationManager,
    processing_category,
)
from torrent_panel.services.processing_progress import ProcessingProgressRegistry  # noqa: E402
from common.performance import JobManager  # noqa: E402

HASH = "a" * 40
OTHER_HASH = "b" * 40


class FakeQbit:
    def __init__(self) -> None:
        self.torrents_calls = 0
        self.torrents_payload: list[dict] = []

    async def torrents(self):
        self.torrents_calls += 1
        return list(self.torrents_payload)


def build_manager(tmp: Path, *, history_limit: int = 60, enabled: bool = True):
    qbit = FakeQbit()
    manager = MediaAutomationManager(
        qbit,  # type: ignore[arg-type]
        MediaAutomationConfig(
            enabled=enabled,
            poll_seconds=8,
            debounce_seconds=1,
            jellyfin_delay_seconds=0,
            max_rclone_retries=1,
            max_mount_retries=1,
            max_jellyfin_retries=1,
            history_limit=history_limit,
            state_path=tmp / "state.json",
            mount_path="/mnt/ultra-media",
            rclone_refresh_mode="rc",
            rclone_rc_refresh_url="http://127.0.0.1:5572/vfs/refresh",
            rclone_rc_refresh_dir="",
            rclone_systemd_unit="",
            rclone_systemd_restart_cmd="",
            jellyfin_api_url="http://127.0.0.1:8096",
            jellyfin_api_key="token",
            jellyfin_library_map={"films": "lib-films", "series": "lib-series"},
            jellyfin_global_fallback=True,
            auto_organize_qbit_root="/home/micilico/downloads/qbittorrent",
        ),
    )
    return qbit, manager


def entry_with(manager, *, name="Movie", torrent_hash=HASH, state="completed", **extra):
    entry = manager._create_history_entry(
        {
            "hash": torrent_hash,
            "name": name,
            "progress": 1,
            "completionOn": 10,
            "category": "films",
            "savePath": "/home/micilico/downloads/qbittorrent/Films",
        }
    )
    entry["state"] = state
    entry["stateLabel"] = "Terminé"
    entry.update(extra)
    return entry


class CategoryMappingTests(unittest.TestCase):
    def test_error_has_priority_over_skipped_organize(self):
        self.assertEqual(
            processing_category(
                entry_state="partial_failure",
                processing={"stage": "partial_failure", "status": "partial_failure"},
                organize_status="skipped",
            ),
            "verify",
        )

    def test_interrupted_is_verify_not_active(self):
        self.assertEqual(
            processing_category(entry_state="interrupted", processing={"stage": "failed", "status": "failed"}),
            "verify",
        )

    def test_completed_with_skipped_organize_is_skipped(self):
        self.assertEqual(
            processing_category(
                entry_state="completed",
                processing={"stage": "skipped", "status": "skipped"},
                organize_status="skipped",
            ),
            "skipped",
        )

    def test_active_and_plain_completed(self):
        self.assertEqual(processing_category(processing={"stage": "moving", "status": "active"}), "active")
        self.assertEqual(
            processing_category(entry_state="completed", processing={"stage": "completed", "status": "completed"}),
            "completed",
        )

    def test_legacy_completed_without_processing(self):
        self.assertEqual(processing_category(entry_state="completed"), "completed")


class RegistryRunAndEventsTests(unittest.TestCase):
    def test_parallel_stages_total_is_max_not_sum(self):
        clock = {"now": 100.0}
        registry = ProcessingProgressRegistry()
        with mock.patch.object(pp.time, "monotonic", lambda: clock["now"]):
            registry.publish(HASH, "queued", active_stages=["queued"])
            clock["now"] = 101.0
            # Two parallel branches start together: 3 s and 4 s.
            registry.publish(HASH, "inventory", active_stages=["inventory", "analyzing"])
            clock["now"] = 104.0
            registry.publish(HASH, "analyzing", active_stages=["analyzing"])
            clock["now"] = 105.0
            record = registry.publish(HASH, "completed")
        self.assertEqual(record["stageDurations"]["inventory"], 3.0)
        self.assertEqual(record["stageDurations"]["analyzing"], 4.0)
        # Global measured duration (101 -> 105 for the parallel sequence,
        # plus the initial queued second) is never the 3 + 4 sum.
        self.assertEqual(record["durationSeconds"], 5.0)
        self.assertNotEqual(record["durationSeconds"], 7.0)

    def test_events_bounded_and_truncation_flagged(self):
        clock = {"now": 0.0}
        registry = ProcessingProgressRegistry()
        with mock.patch.object(pp.time, "monotonic", lambda: clock["now"]):
            registry.publish(HASH, "queued")
            for index in range(60):
                clock["now"] += 1.0
                registry.publish(HASH, "inventory" if index % 2 == 0 else "analyzing")
            record = registry.get(HASH)
        self.assertEqual(len(record["events"]), pp.PROCESSING_MAX_EVENTS)
        self.assertTrue(record["eventsTruncated"])

    def test_attempt_changes_are_events(self):
        registry = ProcessingProgressRegistry()
        registry.publish(HASH, "refreshing_source", attempt=1, max_attempts=3)
        registry.publish(HASH, "refreshing_source", attempt=2, max_attempts=3)
        registry.publish(HASH, "inventory")
        record = registry.get(HASH)
        stages = [(e["stage"], e.get("attempt")) for e in record["events"]]
        self.assertIn(("refreshing_source", 1), stages)
        self.assertIn(("refreshing_source", 2), stages)
        self.assertIn(("inventory", None), stages)

    def test_active_branches_change_without_primary_stage_change_is_event(self):
        clock = {"now": 0.0}
        base = datetime(2026, 1, 1, tzinfo=UTC)
        registry = ProcessingProgressRegistry()
        with (
            mock.patch.object(pp.time, "monotonic", lambda: clock["now"]),
            mock.patch.object(pp, "_now_iso", lambda: (base + timedelta(seconds=clock["now"])).isoformat()),
        ):
            registry.publish(HASH, "inventory", active_stages=["inventory"])
            clock["now"] = 2.0
            # Same primary stage, but a parallel branch joins.
            registry.publish(HASH, "inventory", active_stages=["inventory", "analyzing"])
            clock["now"] = 5.0
            # Same primary stage, parallel branch leaves.
            registry.publish(HASH, "inventory", active_stages=["inventory"])
            clock["now"] = 9.0
            record = registry.publish(HASH, "completed")
        events = record["events"]
        self.assertEqual([e["stage"] for e in events], ["inventory", "inventory", "inventory", "completed"])
        self.assertEqual(events[1]["kind"], "active_stages")
        self.assertEqual(events[1]["activeStages"], ["inventory", "analyzing"])
        self.assertEqual(events[2]["kind"], "active_stages")
        self.assertEqual(events[2]["activeStages"], ["inventory"])
        # Closed segments carry endedAt + monotone duration; the open
        # terminal segment has no invented end yet at publish time it is
        # the closing transition itself.
        self.assertEqual(events[0]["durationSeconds"], 2.0)
        self.assertEqual(events[0]["endedAt"], (base + timedelta(seconds=2)).isoformat())
        self.assertEqual(events[1]["durationSeconds"], 3.0)
        self.assertEqual(events[1]["endedAt"], (base + timedelta(seconds=5)).isoformat())
        self.assertEqual(events[2]["durationSeconds"], 4.0)
        self.assertEqual(events[2]["endedAt"], (base + timedelta(seconds=9)).isoformat())
        self.assertNotIn("endedAt", events[3])
        self.assertNotIn("durationSeconds", events[3])
        self.assertNotIn("_mono", events[1])
        # stageDurations semantics are unchanged (cumulative per stage).
        self.assertEqual(record["stageDurations"]["analyzing"], 3.0)
        self.assertEqual(record["stageDurations"]["inventory"], 9.0)

    def test_attempt_change_closes_previous_segment(self):
        clock = {"now": 0.0}
        base = datetime(2026, 1, 1, tzinfo=UTC)
        registry = ProcessingProgressRegistry()
        with (
            mock.patch.object(pp.time, "monotonic", lambda: clock["now"]),
            mock.patch.object(pp, "_now_iso", lambda: (base + timedelta(seconds=clock["now"])).isoformat()),
        ):
            registry.publish(HASH, "refreshing_source", attempt=1, max_attempts=3)
            clock["now"] = 4.0
            registry.publish(HASH, "refreshing_source", attempt=2, max_attempts=3)
            clock["now"] = 10.0
            record = registry.publish(HASH, "inventory")
        events = record["events"]
        self.assertEqual([e.get("attempt") for e in events], [1, 2, None])
        self.assertEqual(events[0]["durationSeconds"], 4.0)
        self.assertEqual(events[0]["endedAt"], (base + timedelta(seconds=4)).isoformat())
        self.assertEqual(events[1]["durationSeconds"], 6.0)
        self.assertNotIn("endedAt", events[2])
        self.assertNotIn("durationSeconds", events[2])

    def test_open_segment_has_no_invented_end_or_duration(self):
        clock = {"now": 3.0}
        registry = ProcessingProgressRegistry()
        with mock.patch.object(pp.time, "monotonic", lambda: clock["now"]):
            record = registry.publish(HASH, "queued")
        self.assertEqual(len(record["events"]), 1)
        self.assertNotIn("endedAt", record["events"][0])
        self.assertNotIn("durationSeconds", record["events"][0])

    def test_zero_duration_is_a_valid_measurement(self):
        clock = {"now": 50.0}
        registry = ProcessingProgressRegistry()
        with mock.patch.object(pp.time, "monotonic", lambda: clock["now"]):
            registry.publish(HASH, "queued")
            record = registry.publish(HASH, "completed")
        self.assertEqual(record["durationSeconds"], 0.0)

    def test_queued_after_terminal_starts_a_distinct_run(self):
        clock = {"now": 0.0}
        base = datetime(2026, 1, 1, tzinfo=UTC)
        registry = ProcessingProgressRegistry()
        with (
            mock.patch.object(pp.time, "monotonic", lambda: clock["now"]),
            mock.patch.object(pp, "_now_iso", lambda: (base + timedelta(seconds=clock["now"])).isoformat()),
        ):
            registry.publish(HASH, "moving", name="Movie", destination_label="Films/Sequel")
            clock["now"] = 5.0
            first = registry.publish(HASH, "completed")
            clock["now"] = 9.0
            second = registry.publish(HASH, "queued")
        self.assertEqual(first["destinationLabel"], "Films")
        self.assertNotEqual(first["runId"], second["runId"])
        self.assertNotEqual(first["startedAt"], second["startedAt"])
        self.assertEqual([e["stage"] for e in second["events"]], ["queued"])
        self.assertEqual(second["stages"], ["queued"])
        self.assertEqual(second["destinationLabel"], "")
        self.assertEqual(second["name"], "")

    def test_snapshot_omits_events_but_get_keeps_them(self):
        registry = ProcessingProgressRegistry()
        registry.publish(HASH, "inventory")
        self.assertNotIn("events", registry.snapshot()["records"][HASH])
        self.assertTrue(registry.get(HASH)["events"])

    def test_bind_entry_keeps_run_id_and_bumps_revision(self):
        registry = ProcessingProgressRegistry()
        published = registry.publish(HASH, "queued", name="Movie")
        revision_before = registry.revision
        bound = registry.bind_entry(HASH, "entry-123")
        self.assertEqual(bound["runId"], published["runId"])
        self.assertEqual(bound["entryId"], "entry-123")
        self.assertGreater(registry.revision, revision_before)
        self.assertEqual(registry.snapshot()["revision"], registry.revision)


class ProcessingViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_provisional_live_item_then_binding_without_duplication(self):
        _qbit, manager = build_manager(self.tmp)
        manager._processing.publish(HASH, "queued", name="Movie")
        view = manager.processing_view()
        self.assertEqual(len(view["items"]), 1)
        provisional = view["items"][0]
        self.assertIsNone(provisional["entryId"])
        self.assertTrue(provisional["runId"])
        self.assertEqual(provisional["category"], "active")

        entry = entry_with(manager, state="rclone_refresh")
        view_after = manager.processing_view()
        matching = [i for i in view_after["items"] if i["hash"] == HASH]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["entryId"], entry["id"])
        self.assertEqual(matching[0]["runId"], provisional["runId"])

    def test_evicted_terminal_live_records_do_not_reappear(self):
        _qbit, manager = build_manager(self.tmp, history_limit=10)
        for index in range(15):
            torrent_hash = f"{index + 1:040x}"
            manager._processing.publish(torrent_hash, "queued", name=f"T{index}")
            entry = entry_with(manager, name=f"T{index}", torrent_hash=torrent_hash, state="completed")
            manager._bind_processing_entry(torrent_hash, entry["id"])
            manager._processing.publish(torrent_hash, "inventory")
            manager._processing.publish(torrent_hash, "completed")
            manager._close_processing_records([entry])
        self.assertEqual(len(manager._history), 10)
        view = manager.processing_view()
        self.assertEqual(len(view["items"]), 10)
        self.assertEqual(
            [item["name"] for item in view["items"]],
            [f"T{i}" for i in range(14, 4, -1)],
        )
        self.assertEqual(manager.processing_live_view()["activeItems"], [])

    def test_history_revision_unchanged_while_active_then_changes_on_close(self):
        _qbit, manager = build_manager(self.tmp, history_limit=10)
        seed = entry_with(manager, name="Seed", torrent_hash=OTHER_HASH, state="completed")
        seed["processing"] = {"stage": "completed", "status": "completed", "durationSeconds": 1.0, "startedAt": "2026-01-01T00:00:00+00:00", "stages": [], "stageDurations": {}}
        baseline = manager.processing_view()["historyRevision"]
        self.assertEqual(baseline, manager.processing_live_view()["historyRevision"])
        # Creating and progressing an active entry must not move the
        # terminal revision (no eviction has happened yet).
        manager._processing.publish(HASH, "queued", name="Movie")
        active = entry_with(manager, state="pending")
        self.assertEqual(baseline, manager.processing_view()["historyRevision"])
        manager._update_entry_state(active, "organizing", "Rangement")
        manager._mark_step(active, "organize", "success", "ok")
        manager._processing.publish(HASH, "inventory")
        self.assertEqual(baseline, manager.processing_view()["historyRevision"])
        self.assertEqual(baseline, manager.processing_live_view()["historyRevision"])
        # Live payload contains only the active row, without the seed terminal.
        live = manager.processing_live_view()
        self.assertEqual([i["entryId"] for i in live["activeItems"]], [active["id"]])
        # Closing the active entry makes it terminal history: revision moves.
        manager._update_entry_state(active, "completed", "Terminé")
        manager._processing.publish(HASH, "completed")
        manager._close_processing_records([active])
        self.assertNotEqual(baseline, manager.processing_view()["historyRevision"])
        self.assertNotEqual(baseline, manager.processing_live_view()["historyRevision"])
        self.assertEqual(manager.processing_live_view()["activeItems"], [])

    def test_history_revision_stable_and_changes_on_terminal_mutation(self):
        _qbit, manager = build_manager(self.tmp, history_limit=10)
        entry = entry_with(manager, state="completed")
        first = manager.processing_view()["historyRevision"]
        self.assertEqual(first, manager.processing_view()["historyRevision"])
        self.assertEqual(first, manager.processing_live_view()["historyRevision"])
        self.assertIsInstance(first, str)
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "completed")
        manager._close_processing_records([entry])
        second = manager.processing_view()["historyRevision"]
        self.assertNotEqual(first, second)
        self.assertEqual(second, manager.processing_live_view()["historyRevision"])
        # A retained-entry mutation through the central helpers also moves it.
        manager._mark_step(entry, "rclone", "success", "ok", attempts=1)
        self.assertNotEqual(second, manager.processing_view()["historyRevision"])

    def test_two_executions_of_same_torrent_keep_distinct_chronologies(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="completed")
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "inventory")
        manager._processing.publish(HASH, "completed")
        manager._close_processing_records([entry])
        first_run = entry["processing"]["runId"]

        manager._processing.publish(HASH, "queued", name="Movie")
        manager._processing.publish(HASH, "analyzing")
        view = manager.processing_view()
        items = [i for i in view["items"] if i["hash"] == HASH]
        self.assertEqual(len(items), 2)
        by_category = {i["category"]: i for i in items}
        self.assertEqual(by_category["completed"]["runId"], first_run)
        self.assertEqual(
            [e["stage"] for e in by_category["completed"]["events"]],
            ["queued", "inventory", "completed"],
        )
        self.assertEqual(
            [e["stage"] for e in by_category["active"]["events"]],
            ["queued", "analyzing"],
        )
        self.assertNotEqual(by_category["active"]["runId"], first_run)

    def test_projection_excludes_paths_and_secrets(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(
            manager,
            state="completed",
            organize={
                "status": "success",
                "result": "Rangement terminé",
                "organizeStatus": "organized",
                "targetPath": "/mnt/ultra-media/qbittorrent/Films/Mon Film",
                "pausedDurationSeconds": 2.5,
                "pausedDurationComplete": True,
                "detectionToSeedSeconds": 7.0,
                "organizationDurationSeconds": 3.0,
            },
            jellyfin={"status": "success", "result": "Scan Jellyfin lancé.", "library": "lib-films", "scope": "targeted"},
            errorMessage="",
        )
        entry["processing"] = {
            "stage": "completed",
            "status": "completed",
            "runId": "run1",
            "entryId": entry["id"],
            "startedAt": "2026-01-01T00:00:00+00:00",
            "finishedAt": "2026-01-01T00:00:10+00:00",
            "durationSeconds": 10.0,
            "stageDurations": {"inventory": 4.0},
            "stages": ["inventory"],
            "events": [{"stage": "inventory", "at": "2026-01-01T00:00:01+00:00", "activeStages": ["inventory"]}],
            "eventsTruncated": False,
            "reason": "Échec sur /home/micilico/downloads/qbittorrent/Films/secret.mkv refusé https://internal.example/x",
        }
        view = manager.processing_view()
        item = view["items"][0]
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("/home/micilico", blob)
        self.assertNotIn("internal.example", blob)
        self.assertIn("[chemin masqué]", blob)
        self.assertNotIn("savePath", blob)
        self.assertNotIn("targetPath", blob)
        self.assertEqual(item["destinationPath"], "qbittorrent/Films/Mon Film")
        self.assertEqual(item["durations"]["pausedSeconds"], 2.5)
        self.assertEqual(item["durations"]["beforeSeedSeconds"], 7.0)
        self.assertEqual(item["durations"]["organizeSeconds"], 3.0)
        self.assertEqual(item["steps"]["jellyfin"]["scope"], "targeted")
        self.assertNotIn("library", json.dumps(item["steps"]["jellyfin"]))

    def test_project_events_exposes_segment_bounds_only_when_measured(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="completed")
        entry["processing"] = {
            "stage": "completed", "status": "completed", "durationSeconds": 9.0,
            "startedAt": "2026-01-01T00:00:00+00:00", "stages": ["inventory"], "stageDurations": {"inventory": 9.0},
            "events": [
                {"stage": "inventory", "at": "2026-01-01T00:00:00+00:00", "endedAt": "2026-01-01T00:00:02+00:00", "durationSeconds": 2.0, "activeStages": ["inventory"], "kind": "active_stages", "_mono": 123.0},
                {"stage": "analyzing", "at": "2026-01-01T00:00:02+00:00", "activeStages": ["analyzing"]},
            ],
        }
        item = manager.processing_view()["items"][0]
        self.assertEqual(item["events"][0]["endedAt"], "2026-01-01T00:00:02+00:00")
        self.assertEqual(item["events"][0]["durationSeconds"], 2.0)
        self.assertEqual(item["events"][0]["kind"], "active_stages")
        self.assertNotIn("_mono", json.dumps(item))
        # Legacy/open segment: no invented bounds.
        self.assertNotIn("endedAt", item["events"][1])
        self.assertNotIn("durationSeconds", item["events"][1])

    def test_destination_validation_rejects_unrelated_paths(self):
        _qbit, manager = build_manager(self.tmp)
        self.assertIsNone(manager._validated_relative_destination("/etc/passwd"))
        self.assertIsNone(manager._validated_relative_destination("../../etc"))
        self.assertIsNone(manager._validated_relative_destination(""))
        self.assertEqual(
            manager._validated_relative_destination("/home/micilico/downloads/qbittorrent/Films/X"),
            "qbittorrent/Films/X",
        )

    def test_fixtures_success_partial_interrupted_skipped(self):
        _qbit, manager = build_manager(self.tmp)
        success = entry_with(manager, name="OK", torrent_hash=HASH, state="completed")
        success["processing"] = {
            "stage": "completed", "status": "completed", "durationSeconds": 12.0,
            "startedAt": "2026-01-01T00:00:00+00:00", "stages": ["inventory"], "stageDurations": {},
        }
        partial = entry_with(manager, name="Partial", torrent_hash=OTHER_HASH, state="partial_failure")
        partial["organize"] = {"status": "failed", "result": "Renommage refusé", "organizeStatus": "failed"}
        partial["processing"] = {
            "stage": "partial_failure", "status": "partial_failure", "durationSeconds": 3.0,
            "startedAt": "2026-01-01T00:00:00+00:00", "stages": ["renaming"], "stageDurations": {},
            "failedStage": "renaming", "reason": "Renommage refusé",
        }
        view = manager.processing_view()
        by_name = {i["name"]: i for i in view["items"]}
        self.assertEqual(by_name["OK"]["category"], "completed")
        self.assertEqual(by_name["OK"]["durationSeconds"], 12.0)
        self.assertEqual(by_name["Partial"]["category"], "verify")
        self.assertEqual(by_name["Partial"]["failedStage"], "renaming")

    def test_retry_after_restart_merges_unbound_active_record(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="rclone_refresh")
        entry["processing"] = {
            "stage": "failed", "status": "failed", "durationSeconds": 3.0,
            "startedAt": "2026-01-01T00:00:00+00:00", "stages": [], "stageDurations": {},
            "reason": "ancien échec",
        }
        # Registry was reset (restart) then retry's first publish recreated
        # an unbound record: the view must show ONE active row for the entry.
        manager._processing.publish(HASH, "refreshing_source", name="Movie")
        items = [i for i in manager.processing_view()["items"] if i["hash"] == HASH]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["entryId"], entry["id"])
        self.assertEqual(items[0]["category"], "active")

    def test_disabled_automation_keeps_history_consultable(self):
        _qbit, manager = build_manager(self.tmp, enabled=False)
        entry_with(manager, state="completed")
        view = manager.processing_view()
        self.assertFalse(view["enabled"])
        self.assertEqual(len(view["items"]), 1)
        self.assertEqual(view["items"][0]["category"], "completed")

    def test_corrupt_processing_types_do_not_break_projection(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="completed")
        entry["processing"] = {
            "stage": "completed",
            "status": "completed",
            "stageDurations": ["not-a-dict"],
            "stages": {"inventory": True},
            "events": "not-a-list",
            "durationSeconds": "NaN-ish",
        }
        item = manager.processing_view()["items"][0]
        self.assertEqual(item["stageDurations"], {})
        self.assertEqual(item["stages"], [])
        self.assertEqual(item["events"], [])
        self.assertIsNone(item["durationSeconds"])

    def test_legacy_entry_without_processing_has_no_fabricated_times(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="completed")
        entry.pop("processing", None)
        item = manager.processing_view()["items"][0]
        self.assertIsNone(item["durationSeconds"])
        self.assertEqual(item["events"], [])
        self.assertEqual(item["stageDurations"], {})
        self.assertEqual(item["category"], "completed")

    def test_close_copies_final_measures_after_terminal(self):
        _qbit, manager = build_manager(self.tmp)
        entry = entry_with(manager, state="completed")
        manager._processing.publish(HASH, "queued", name="Movie")
        manager._bind_processing_entry(HASH, entry["id"])
        manager._processing.publish(HASH, "inventory")
        manager._close_processing_records([entry])
        # The entry was still active at copy time; the persisted copy must
        # nevertheless carry the terminal stage and measured duration.
        self.assertEqual(entry["processing"]["stage"], "completed")
        self.assertIsNotNone(entry["processing"]["durationSeconds"])
        self.assertTrue(entry["processing"]["events"])


class RetentionAndRestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def _create_many(self, manager, count):
        ids = []
        for index in range(count):
            entry = manager._create_history_entry(
                {"hash": f"{index:040x}", "name": f"T{index}", "progress": 1, "completionOn": 10 + index, "category": "films"}
            )
            entry["state"] = "completed"
            entry["updatedAt"] = f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}+00:00" if index < 60 else f"2026-01-01T01:{(index - 60) // 60:02d}:{(index - 60) % 60:02d}+00:00"
            ids.append(entry["id"])
        return ids

    def test_65_entries_keep_60_newest_across_restart(self):
        _qbit, manager = build_manager(self.tmp, history_limit=60)
        ids = self._create_many(manager, 65)
        manager._save_state()
        persisted = json.loads((self.tmp / "state.json").read_text(encoding="utf-8"))
        self.assertEqual([e["id"] for e in persisted["history"]], list(reversed(ids[-60:])))

        restarted_qbit, restarted = build_manager(self.tmp, history_limit=60)
        restarted._load_state()
        self.assertEqual([e["id"] for e in restarted._history], list(reversed(ids[-60:])))

    def test_reduced_limit_keeps_10_newest(self):
        _qbit, manager = build_manager(self.tmp, history_limit=60)
        ids = self._create_many(manager, 65)
        manager._save_state()
        _q, reduced = build_manager(self.tmp, history_limit=10)
        reduced._load_state()
        self.assertEqual([e["id"] for e in reduced._history], list(reversed(ids[-10:])))

    def test_interrupted_entries_are_not_pending_after_restart(self):
        _qbit, manager = build_manager(self.tmp, history_limit=10)
        entry = entry_with(manager, state="organizing")
        entry["errorMessage"] = ""
        manager._save_state()
        _q, restarted = build_manager(self.tmp, history_limit=10)
        restarted._load_state()
        self.assertEqual(restarted._history[0]["state"], "interrupted")
        self.assertEqual(restarted._history[0]["stateLabel"], "Interrompu")
        self.assertEqual(restarted._pending_hashes, set())
        item = restarted.processing_view()["items"][0]
        self.assertEqual(item["category"], "verify")
        self.assertEqual(item["statusLabel"], "Interrompu")

    def test_interrupted_entry_and_pending_same_hash_coexist(self):
        _qbit, manager = build_manager(self.tmp, history_limit=10)
        entry = entry_with(manager, state="organizing")
        manager._pending_hashes = {HASH}
        manager._pending_torrents = {HASH: {"hash": HASH, "name": "Movie"}}
        manager._save_state()
        _q, restarted = build_manager(self.tmp, history_limit=10)
        restarted._load_state()
        self.assertEqual(restarted._history[0]["id"], entry["id"])
        self.assertEqual(restarted._history[0]["state"], "interrupted")
        self.assertEqual(restarted._pending_hashes, {HASH})

    def test_old_file_without_processing_reads_without_migration(self):
        payload = {
            "processed": {},
            "history": [
                {
                    "id": "old1",
                    "torrentHash": HASH,
                    "torrentName": "Legacy",
                    "state": "completed",
                    "stateLabel": "Terminé",
                    "completedAt": "2025-01-01T00:00:00+00:00",
                    "updatedAt": "2025-01-01T00:00:00+00:00",
                    "organize": {"status": "success", "result": "ok"},
                    "rclone": {"status": "success", "result": "ok"},
                    "mount": {"status": "success", "result": "ok"},
                    "jellyfin": {"status": "success", "result": "ok"},
                    "errorMessage": "",
                }
            ],
            "pending": {},
        }
        (self.tmp / "state.json").write_text(json.dumps(payload), encoding="utf-8")
        _q, manager = build_manager(self.tmp, history_limit=10)
        manager._load_state()
        item = manager.processing_view()["items"][0]
        self.assertEqual(item["name"], "Legacy")
        self.assertIsNone(item["durationSeconds"])


class LiveAndRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_processing_topic_reads_memory_only(self):
        from fastapi import FastAPI

        tmp = Path(tempfile.mkdtemp())
        qbit, manager = build_manager(tmp)
        manager._processing.publish(HASH, "queued", name="Movie")
        app = FastAPI()
        app.state.qbit = qbit
        app.state.media_automation = manager
        hub = build_live_hub(app, JobManager())
        self.assertIn("processing", parse_topics("processing"))
        frame = await hub.refresh("processing")
        self.assertEqual(frame["data"]["topic"], "processing")
        payload = frame["data"]["data"]
        self.assertEqual(set(payload), {"enabled", "activeItems", "historyRevision", "generatedAt"})
        self.assertEqual(len(payload["activeItems"]), 1)
        self.assertEqual(payload["activeItems"][0]["category"], "active")
        self.assertIsInstance(payload["historyRevision"], str)
        self.assertTrue(payload["historyRevision"])
        # The processing topic never calls qBittorrent.
        self.assertEqual(qbit.torrents_calls, 0)
        first_hash = hub._sections["processing"].latest_hash
        await hub.refresh("processing")
        self.assertEqual(hub._sections["processing"].latest_hash, first_hash)
        # A real change (new attempt on the same stage) alters the fingerprint.
        manager._processing.publish(HASH, "queued", attempt=2, max_attempts=3)
        await hub.refresh("processing")
        self.assertNotEqual(hub._sections["processing"].latest_hash, first_hash)

    def test_processing_route_and_legacy_snapshot_compat(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from torrent_panel.routes.media_automation import router

        tmp = Path(tempfile.mkdtemp())
        _qbit, manager = build_manager(tmp)
        entry_with(manager, state="completed")
        app = FastAPI()
        app.state.media_automation = manager
        app.include_router(router, prefix="/api")
        client = TestClient(app)
        legacy = client.get("/api/media-workflows").json()
        self.assertEqual(set(legacy), {"enabled", "entries", "notification", "processing"})
        view = client.get("/api/media-workflows/processing").json()
        self.assertIn("items", view)
        self.assertIn("historyRevision", view)
        self.assertIsInstance(view["historyRevision"], str)
        self.assertNotIn("savePath", json.dumps(view))


if __name__ == "__main__":
    unittest.main()
