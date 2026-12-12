import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel import config as panel_config  # noqa: E402
from torrent_panel.services import media_automation as media_automation_service  # noqa: E402
from torrent_panel.services.media_automation import (  # noqa: E402
    MediaAutomationConfig,
    MediaAutomationManager,
)

HASH_A = "a" * 40
HASH_B = "b" * 40


class FakeQbit:
    def __init__(self):
        self.torrents_payload = []

    async def torrents(self):
        return list(self.torrents_payload)


def _torrent(torrent_hash, progress):
    return {
        "hash": torrent_hash,
        "name": f"Torrent {torrent_hash[:1]}",
        "progress": progress,
        "completionOn": 10 if progress >= 1 else 0,
        "category": "films",
    }


class MediaAutomationPerfTests(unittest.IsolatedAsyncioTestCase):
    def build_manager(self, *, enabled=True, **overrides):
        temp_dir = Path(tempfile.mkdtemp())
        fields = {
            "enabled": enabled,
            "poll_seconds": 2,
            "debounce_seconds": 0.5,
            "jellyfin_delay_seconds": 0,
            "max_rclone_retries": 1,
            "max_mount_retries": 1,
            "max_jellyfin_retries": 1,
            "history_limit": 10,
            "state_path": temp_dir / "state.json",
            "mount_path": str(temp_dir),
            "rclone_refresh_mode": "rc",
            "rclone_rc_refresh_url": "http://127.0.0.1:5572/vfs/refresh",
            "rclone_rc_refresh_dir": "",
            "rclone_systemd_unit": "",
            "rclone_systemd_restart_cmd": "",
            "jellyfin_api_url": "http://127.0.0.1:8096",
            "jellyfin_api_key": "token",
            "jellyfin_library_map": {"films": "lib-films"},
            "jellyfin_global_fallback": True,
        }
        fields.update(overrides)
        return MediaAutomationManager(FakeQbit(), MediaAutomationConfig(**fields))

    def test_observe_external_snapshot_disabled_returns_empty(self):
        manager = self.build_manager(enabled=False)
        manager.observe_torrents([_torrent(HASH_A, 0.5)], allow_enqueue=False)
        self.assertEqual(manager.observe_external_snapshot([_torrent(HASH_A, 1)]), [])
        self.assertEqual(manager._pending_hashes, set())

    def test_observe_external_snapshot_enqueues_once(self):
        manager = self.build_manager(enabled=True)
        manager.observe_torrents([_torrent(HASH_A, 0.5)], allow_enqueue=False)
        self.assertEqual(manager.observe_external_snapshot([_torrent(HASH_A, 1)]), [HASH_A])
        self.assertEqual(manager.observe_external_snapshot([_torrent(HASH_A, 1)]), [])

    def test_pending_since_set_once_per_debounce_window(self):
        manager = self.build_manager(enabled=True)
        manager.observe_torrents(
            [_torrent(HASH_A, 0.5), _torrent(HASH_B, 0.5)], allow_enqueue=False
        )
        manager.observe_external_snapshot([_torrent(HASH_A, 1), _torrent(HASH_B, 0.5)])
        first_since = manager._pending_since
        self.assertIsNotNone(first_since)
        manager.observe_external_snapshot([_torrent(HASH_A, 1), _torrent(HASH_B, 1)])
        self.assertEqual(manager._pending_since, first_since)
        self.assertEqual(manager._pending_hashes, {HASH_A, HASH_B})

    async def test_process_pending_batch_resets_pending_since(self):
        manager = self.build_manager(enabled=True)
        manager.observe_torrents([_torrent(HASH_A, 0.5)], allow_enqueue=False)
        manager.observe_external_snapshot([_torrent(HASH_A, 1)])
        self.assertIsNotNone(manager._pending_since)
        manager._run_full_workflow = mock.AsyncMock()
        await manager.process_pending_batch()
        self.assertIsNone(manager._pending_since)

    async def test_refresh_rclone_deduplicates_inflight_same_args(self):
        manager = self.build_manager(enabled=True)
        calls = []

        async def counting_inner(**kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0.05)

        manager._refresh_rclone_inner = counting_inner
        await asyncio.gather(
            manager.refresh_rclone(dirs=["qbittorrent"]),
            manager.refresh_rclone(dirs=["qbittorrent"]),
        )
        self.assertEqual(len(calls), 1)

    async def test_refresh_rclone_different_recursive_not_deduplicated(self):
        manager = self.build_manager(enabled=True)
        calls = []

        async def counting_inner(**kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0.05)

        manager._refresh_rclone_inner = counting_inner
        await asyncio.gather(
            manager.refresh_rclone(dirs=["qbittorrent"], recursive=True),
            manager.refresh_rclone(dirs=["qbittorrent"], recursive=False),
        )
        self.assertEqual(len(calls), 2)

    def test_close_processing_records_attaches_processing_summary(self):
        manager = self.build_manager(enabled=True)
        manager._processing.publish(HASH_A, "queued", name="Movie")
        manager._processing.publish(HASH_A, "completed", reason="Traitement terminé.")
        entry = manager._create_history_entry(_torrent(HASH_A, 1))
        manager._close_processing_records([entry])
        processing = entry["processing"]
        self.assertEqual(processing["stage"], "completed")
        self.assertEqual(processing["status"], "completed")
        self.assertIsNotNone(processing["startedAt"])
        self.assertIsNotNone(processing["finishedAt"])
        self.assertIsNotNone(processing["durationSeconds"])
        self.assertIsInstance(processing["stageDurations"], dict)
        self.assertIsInstance(processing["stages"], list)
        self.assertIn("failedStage", processing)
        self.assertIn("reason", processing)
        self.assertIn("code", processing)

    def test_new_config_defaults_and_builder_clamps(self):
        config = self.build_manager()._config
        self.assertTrue(config.auto_organize_targeted_inventory_enabled)
        self.assertTrue(config.auto_organize_adaptive_poll_enabled)
        self.assertEqual(config.auto_organize_prepare_concurrency, 3)
        self.assertEqual(config.auto_organize_rclone_concurrency, 2)
        self.assertEqual(config.auto_organize_inventory_concurrency, 2)
        self.assertFalse(config.auto_organize_preanalysis_enabled)
        self.assertEqual(config.auto_organize_preanalysis_threshold, 0.95)
        self.assertFalse(config.auto_organize_manifest_index_enabled)
        self.assertEqual(config.debounce_seconds, 0.5)

        with (
            mock.patch.object(media_automation_service, "AUTO_ORGANIZE_PREPARE_CONCURRENCY", 99),
            mock.patch.object(media_automation_service, "AUTO_ORGANIZE_RCLONE_CONCURRENCY", 0),
            mock.patch.object(media_automation_service, "AUTO_ORGANIZE_INVENTORY_CONCURRENCY", 99),
            mock.patch.object(media_automation_service, "AUTO_ORGANIZE_PREANALYSIS_THRESHOLD", 2.0),
        ):
            built = media_automation_service.build_media_automation_config()
        self.assertEqual(built.auto_organize_prepare_concurrency, 8)
        self.assertEqual(built.auto_organize_rclone_concurrency, 1)
        self.assertEqual(built.auto_organize_inventory_concurrency, 8)
        self.assertEqual(built.auto_organize_preanalysis_threshold, 1.0)

    def test_debounce_default_is_half_second_when_env_unset(self):
        if os.getenv("TORRENT_PANEL_MEDIA_AUTOMATION_DEBOUNCE_SECONDS") is not None:
            self.skipTest("debounce env override set")
        self.assertEqual(panel_config.MEDIA_AUTOMATION_DEBOUNCE_SECONDS, 0.5)
        self.assertEqual(media_automation_service.build_media_automation_config().debounce_seconds, 0.5)


if __name__ == "__main__":
    unittest.main()
