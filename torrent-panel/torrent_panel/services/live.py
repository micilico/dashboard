from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI

from common.performance import JobManager, SharedSectionHub
from .monitoring import now_iso

from ..config import (
    LIVE_DASHBOARD_INTERVAL_SECONDS,
    LIVE_DATA_INTERVAL_SECONDS,
    LIVE_MEDIA_INTERVAL_SECONDS,
    LIVE_PROCESSING_INTERVAL_SECONDS,
    LIVE_SLOW_INTERVAL_SECONDS,
    LIVE_STATUS_INTERVAL_SECONDS,
    LIVE_TORRENTS_INTERVAL_SECONDS,
)
from .flows import data_snapshot
from .monitoring import (
    activity_snapshot,
    dashboard_snapshot,
    health_snapshot,
    jellyfin_snapshot,
    stats_snapshot,
    storage_snapshot,
)
from .relink import relink_status

logger = logging.getLogger(__name__)

VALID_TOPICS = frozenset(
    {
        "torrents",
        "dashboard",
        "storage",
        "activity",
        "health",
        "media",
        "stats",
        "data",
        "relink",
        "processing",
    }
)

# Per-item volatile fields of the processing live payload: a republish of
# the same active stage refreshes updatedAt without changing anything
# displayable, so the fingerprint ignores it and the hub only broadcasts
# real changes. historyRevision is deliberately kept: it is the signal
# for clients to refetch the full GET projection.
_PROCESSING_VOLATILE_KEYS = frozenset({"updatedAt", "generatedAt"})


def _processing_fingerprint(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _processing_fingerprint(item)
            for key, item in value.items()
            if key not in _PROCESSING_VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_processing_fingerprint(item) for item in value]
    return value
DEFAULT_TOPICS = ("torrents", "dashboard", "relink")

_VOLATILE_FINGERPRINT_KEYS = frozenset(
    {
        "collectedAt",
        "observedAt",
        "generatedAt",
        "checkedAt",
        "lastSuccessfulCheckAt",
        "lastSuccessfulRefreshAt",
        # Sliding window bounds of automation performance: series buckets
        # are UTC-aligned, so only these bounds move on every collect.
        "since",
        "until",
    }
)


def _stable_fingerprint(value: Any) -> Any:
    """Ignore collection timestamps so unchanged snapshots stay quiet on SSE."""
    if isinstance(value, dict):
        return {
            key: _stable_fingerprint(item)
            for key, item in value.items()
            if key not in _VOLATILE_FINGERPRINT_KEYS
        }
    if isinstance(value, list):
        return [_stable_fingerprint(item) for item in value]
    return value


def parse_topics(raw: str | None) -> tuple[str, ...]:
    requested = [item.strip().lower() for item in str(raw or "").split(",") if item.strip()]
    topics = tuple(dict.fromkeys(item for item in requested if item in VALID_TOPICS))
    return topics or DEFAULT_TOPICS


def build_live_hub(app: FastAPI, job_manager: JobManager) -> SharedSectionHub:
    hub = SharedSectionHub(
        job_manager=job_manager,
        default_interval=LIVE_TORRENTS_INTERVAL_SECONDS,
        heartbeat_interval=15.0,
    )
    fingerprints: dict[str, Any] = {}

    async def torrents() -> dict[str, Any]:
        media_automation = getattr(app.state, "media_automation", None)
        torrents_list = await app.state.qbit.torrents()
        observer = getattr(media_automation, "observe_external_snapshot", None)
        if callable(observer):
            try:
                observer(torrents_list)
            except Exception:
                logger.debug("live torrents: observe_external_snapshot failed", exc_info=True)
        processing_snapshot = getattr(media_automation, "processing_snapshot", None)
        result = {
            "torrents": torrents_list,
            "processing": processing_snapshot() if callable(processing_snapshot) else {"records": {}, "activeCount": 0, "waitingCount": 0, "totalActive": 0},
            "observedAt": now_iso(),
        }
        fingerprints["torrents"] = _stable_fingerprint(result)
        return result

    async def dashboard() -> dict[str, Any]:
        result = await dashboard_snapshot(app)
        fingerprints["dashboard"] = _stable_fingerprint(result)
        return result

    async def storage() -> dict[str, Any]:
        result = await storage_snapshot(app)
        fingerprints["storage"] = _stable_fingerprint(result)
        return result

    async def activity() -> dict[str, Any]:
        result = await activity_snapshot(app)
        fingerprints["activity"] = _stable_fingerprint(result)
        return result

    async def health() -> dict[str, Any]:
        result = await health_snapshot(app)
        fingerprints["health"] = _stable_fingerprint(result)
        return result

    async def media() -> dict[str, Any]:
        result = await jellyfin_snapshot()
        fingerprints["media"] = _stable_fingerprint(result)
        return result

    async def stats() -> dict[str, Any]:
        result = await stats_snapshot(app)
        fingerprints["stats"] = _stable_fingerprint(result)
        return result

    async def data() -> dict[str, Any]:
        result = await data_snapshot(app)
        fingerprints["data"] = _stable_fingerprint(result)
        return result

    async def relink() -> dict[str, int]:
        return await relink_status(app.state.qbit)

    async def processing() -> dict[str, Any]:
        # In-memory only (registry + persisted-in-memory history): opening
        # this topic never calls qBittorrent, rclone or Jellyfin, however
        # many tabs subscribe (shared-section hub de-duplicates). Only
        # active rows are sent; historyRevision tells clients to refetch
        # the full GET projection when terminal history changes.
        media_automation = getattr(app.state, "media_automation", None)
        live_factory = getattr(media_automation, "processing_live_view", None)
        if callable(live_factory):
            result = live_factory()
        else:
            view_factory = getattr(media_automation, "processing_view", None)
            if callable(view_factory):
                view = view_factory()
                result = {
                    "enabled": bool(view.get("enabled")),
                    "activeItems": [
                        item for item in (view.get("items") or []) if item.get("category") == "active"
                    ],
                    "historyRevision": str(view.get("historyRevision") or ""),
                    "generatedAt": now_iso(),
                }
            else:
                result = {
                    "enabled": False,
                    "activeItems": [],
                    "historyRevision": "0:",
                    "generatedAt": now_iso(),
                }
        fingerprints["processing"] = _processing_fingerprint(result)
        return result

    hub.register(
        "torrents", torrents, interval=LIVE_TORRENTS_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("torrents"),
    )
    hub.register(
        "dashboard", dashboard, interval=LIVE_DASHBOARD_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("dashboard"),
    )
    hub.register(
        "storage", storage, interval=LIVE_STATUS_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("storage"),
    )
    hub.register(
        "activity", activity, interval=LIVE_STATUS_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("activity"),
    )
    hub.register(
        "health", health, interval=LIVE_STATUS_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("health"),
    )
    hub.register(
        "media", media, interval=LIVE_MEDIA_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("media"),
    )
    hub.register(
        "stats", stats, interval=LIVE_SLOW_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("stats"),
    )
    hub.register(
        "data", data, interval=LIVE_DATA_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("data"),
    )
    hub.register("relink", relink, interval=LIVE_STATUS_INTERVAL_SECONDS)
    hub.register(
        "processing",
        processing,
        interval=LIVE_PROCESSING_INTERVAL_SECONDS,
        fingerprint_factory=lambda: fingerprints.get("processing"),
    )
    return hub
