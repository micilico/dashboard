from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.qbittorrent import QbitError
from torrent_panel.services.stats import StatsStore, sample_transfer_stats


def observe(store: StatsStore, date: str, torrents: list[dict]) -> dict:
    with patch("torrent_panel.services.stats.datetime") as clock:
        clock.now.return_value = datetime.fromisoformat(f"{date}T12:00:00+00:00")
        return store.observe(torrents)


def torrent(key: str, uploaded: int, name: str = "Archive") -> dict:
    return {"hash": key * 40, "name": name, "uploaded": uploaded, "downloaded": 0}


def test_upload_history_uses_deltas_and_keeps_removed_torrents(tmp_path: Path) -> None:
    store = StatsStore(tmp_path / "stats.json", persist_debounce_seconds=0)
    observe(store, "2026-12-01", [torrent("a", 1000), torrent("b", 300)])
    snapshot = observe(store, "2026-12-01", [torrent("a", 1200), torrent("b", 350)])
    items = snapshot["torrentUploads"]["daily"][0]["torrents"]
    assert {item["hash"]: item["uploaded"] for item in items} == {"a" * 40: 200, "b" * 40: 50}
    # Same names never merge; reset counters never introduce negative bytes.
    observe(store, "2026-12-02", [torrent("a", 0, "Renamed")])
    observe(store, "2026-12-02", [torrent("a", 40, "Renamed")])
    snapshot = observe(store, "2026-12-02", [])
    assert snapshot["torrentUploads"]["daily"][0]["torrents"] == items
    assert snapshot["torrentUploads"]["daily"][1]["torrents"][0]["uploaded"] == 40
    store.flush()
    restored = StatsStore(tmp_path / "stats.json").snapshot()["torrentUploads"]
    assert restored["daily"] == snapshot["torrentUploads"]["daily"]
    assert restored["startedAt"].startswith("2026-12-01")


def test_migration_does_not_invent_per_torrent_history(tmp_path: Path) -> None:
    store = StatsStore(tmp_path / "stats.json")
    store._save({"torrents": {"a" * 40: {"uploaded": 100}}, "days": {"2026-11-30": {"uploaded": 100}}})
    first = observe(store, "2026-12-01", [torrent("a", 500)])
    assert first["torrentUploads"]["daily"][0]["torrents"] == []
    second = observe(store, "2026-12-01", [torrent("a", 525)])
    assert second["torrentUploads"]["daily"][0]["torrents"][0]["uploaded"] == 25
    assert first["daily"][0]["uploaded"] == 100


def test_upload_days_are_bounded_and_new_torrents_start_at_zero(tmp_path: Path) -> None:
    store = StatsStore(tmp_path / "stats.json", history_days=7)
    for day in range(1, 10):
        observe(store, f"2026-12-{day:02d}", [torrent("a", day * 100)])
    snapshot = observe(store, "2026-12-09", [torrent("a", 900), torrent("b", 900000)])
    daily = snapshot["torrentUploads"]["daily"]
    assert len(daily) == 7
    assert daily[0]["date"] == "2026-12-03"
    assert all(item["hash"] != "b" * 40 for day in daily for item in day["torrents"])


def test_background_transfer_samples_preserve_other_daily_metrics(tmp_path: Path) -> None:
    store = StatsStore(tmp_path / "stats.json")
    today = datetime.now().astimezone().date().isoformat()
    store.observe([], media_history=[{"completedAt": today}], alerts=[{}], disk={"usedPercent": 42})
    snapshot = store.observe([torrent("a", 100)])
    day = snapshot["daily"][-1]
    assert day["mediaCompleted"] == 1
    assert day["alerts"] == 1
    assert day["diskUsedPercent"] == 42


@pytest.mark.parametrize("offline", [False, True])
def test_sampler_runs_without_browsers_and_preserves_baseline_when_offline(offline: bool) -> None:
    async def run() -> None:
        qbit = SimpleNamespace(torrents=AsyncMock(return_value=[torrent("a", 100)]))
        if offline:
            qbit.torrents.side_effect = QbitError(503, "Unavailable")
        store = SimpleNamespace(observe=Mock())
        app = SimpleNamespace(state=SimpleNamespace(qbit=qbit, stats=store))
        with patch("torrent_panel.services.stats.asyncio.sleep", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await sample_transfer_stats(app, 60)
        qbit.torrents.assert_awaited_once()
        if offline:
            store.observe.assert_not_called()
        else:
            store.observe.assert_called_once_with([torrent("a", 100)])
    asyncio.run(run())
