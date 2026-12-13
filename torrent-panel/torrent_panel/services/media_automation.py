"""Media automation manager – detects completed torrents and runs rclone/Jellyfin workflow."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import posixpath
import re
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException

from ..config import (
    AUTO_ORGANIZE_ADAPTIVE_POLL_ENABLED,
    AUTO_ORGANIZE_ENABLED,
    AUTO_ORGANIZE_INVENTORY_CONCURRENCY,
    AUTO_ORGANIZE_INVENTORY_RETRY_DELAY_SECONDS,
    AUTO_ORGANIZE_MANIFEST_INDEX_ENABLED,
    AUTO_ORGANIZE_PREANALYSIS_ENABLED,
    AUTO_ORGANIZE_PREANALYSIS_THRESHOLD,
    AUTO_ORGANIZE_PREPARE_CONCURRENCY,
    AUTO_ORGANIZE_RCLONE_CONCURRENCY,
    AUTO_ORGANIZE_RESUME_TIMEOUT_SECONDS,
    AUTO_ORGANIZE_TARGETED_INVENTORY_ENABLED,
    AUTO_ORGANIZE_VERIFY_POLL_SECONDS,
    AUTO_ORGANIZE_VERIFY_TIMEOUT_SECONDS,
    JELLYFIN_API_KEY,
    JELLYFIN_API_URL,
    JELLYFIN_LIBRARY_MAP,
    JELLYFIN_GLOBAL_FALLBACK,
    MEDIA_AUTOMATION_DEBOUNCE_SECONDS,
    MEDIA_AUTOMATION_ENABLED,
    MEDIA_AUTOMATION_HISTORY_LIMIT,
    MEDIA_AUTOMATION_JELLYFIN_DELAY_SECONDS,
    MEDIA_AUTOMATION_MAX_JELLYFIN_RETRIES,
    MEDIA_AUTOMATION_MAX_MOUNT_RETRIES,
    MEDIA_AUTOMATION_MAX_RCLONE_RETRIES,
    MEDIA_AUTOMATION_POLL_SECONDS,
    AUTOMATION_METRICS_RETENTION_DAYS,
    AUTOMATION_METRICS_STATE_PATH,
    MEDIA_AUTOMATION_STATE_PATH,
    MEDIA_MOUNT_PATH,
    MONITOR_HTTP_TIMEOUT_SECONDS,
    ORGANIZER_RECHECK_ENABLED,
    PROCESSING_PUBLIC_PREFIX,
    QBIT_SAVE_PATH,
    RCLONE_RC_REFRESH_DIR,
    RCLONE_RC_REFRESH_URL,
    RCLONE_RC_TIMEOUT_SECONDS,
    RCLONE_REFRESH_MODE,
    RCLONE_SYSTEMD_RESTART_CMD,
)
from ..qbittorrent import QbitError, QBittorrentClient
from common import error_detail
from .auto_organize import _REFRESH_ATTEMPTS, _mount_relative_dir, _refresh_with_ancestors, organize_completed_torrent
from .processing_progress import PROCESSING_STAGES, STAGE_LABELS, ProcessingProgressRegistry
from .automation_metrics import AutomationMetricsStore
from .request_stats import record_rclone_coalesced, record_rclone_request

logger = logging.getLogger("torrent_panel.media_automation")


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def sanitize_error_message(message: str) -> str:
    cleaned = re.sub(r"https?://\S+", "[url masquée]", str(message or ""))
    cleaned = re.sub(r"[A-Fa-f0-9]{32,}", "[identifiant masqué]", cleaned)
    return cleaned[:240] or "Erreur non détaillée."


# Entry states that only exist while a workflow is actually running in this
# process. A persisted entry in one of these states at load time was cut off
# by a restart: it is interrupted, never silently resumed (Lot 3).
ACTIVE_ENTRY_STATES = frozenset(
    {"pending", "organizing", "rclone_refresh", "mount_wait", "jellyfin_requested"}
)
TERMINAL_ENTRY_STATES = frozenset({"completed", "failed", "partial_failure", "interrupted"})

PROCESSING_CATEGORY_LABELS = {
    "active": "En cours",
    "completed": "Terminé",
    "verify": "À vérifier",
    "skipped": "Ignoré",
}


def processing_category(
    *,
    entry_state: str = "",
    processing: dict[str, Any] | None = None,
    organize_status: str = "",
) -> str:
    """Map a workflow entry/live record to a filter category (Lot 3).

    Priority: an error (failed/partial/interrupted, at any level) wins over
    a skipped automatic organization ("À vérifier" beats "Ignorés"), while
    a genuinely active treatment is reported as in progress first.
    """
    proc = processing if isinstance(processing, dict) else {}
    if str(proc.get("status") or "") == "active" or entry_state in ACTIVE_ENTRY_STATES:
        return "active"
    proc_stage = str(proc.get("stage") or "")
    if (
        entry_state in {"failed", "partial_failure", "interrupted"}
        or proc_stage in {"failed", "partial_failure"}
        or organize_status in {"failed", "partial_failure"}
    ):
        return "verify"
    if proc_stage == "skipped" or organize_status == "skipped":
        return "skipped"
    return "completed"


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


_ABSOLUTE_PATH_RE = re.compile(r"(?<![\w/])/(?:[\w.\-]+/)+[\w.\-]*")


def _short_text(value: Any, limit: int = 240) -> str:
    """Projection-only text: mask URLs, identifiers AND absolute paths.

    Organizer/exception messages can embed seedbox paths (e.g. a refused
    rename mentioning ``/home/<user>/downloads/...``); the public
    Traitements projection must never carry them, even though the legacy
    authenticated snapshot historically did.
    """
    if not str(value or "").strip():
        return ""
    cleaned = _ABSOLUTE_PATH_RE.sub("[chemin masqué]", sanitize_error_message(str(value)))
    return cleaned.strip()[:limit]


def _rc_refresh_error(payload: Any) -> str | None:
    """Return the error reported in an rclone RC JSON payload, if any.

    HTTP 200 alone does not prove a refresh happened: rclone can signal
    failures inside the JSON body (``error`` key, possibly nested under
    ``result``). An empty/`{}` body and async `jobid` submissions are
    accepted; anything else unexpected is treated as an error so callers
    retry instead of believing a refresh that did not occur.
    """
    if payload is None:
        return None
    if not isinstance(payload, dict):
        return "Réponse RC inattendue"
    error = payload.get("error")
    if error:
        return str(error)[:200]
    result = payload.get("result")
    if isinstance(result, dict):
        if result.get("error"):
            return str(result["error"])[:200]
        # rclone reports per-directory vfs/refresh outcomes inside the
        # result map: "OK" (or empty) on success, or the failure text
        # (e.g. "directory not found") when that dir could not be refreshed.
        # Any other non-empty value is an error, even on HTTP 200.
        for directory, value in result.items():
            if value is None or value == "" or value == "OK":
                continue
            if isinstance(value, dict) and value.get("error"):
                return f"{directory}: {value['error']}"[:200]
            return f"{directory}: {value}"[:200]
    return None


def parse_category_library_map(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in raw.split(","):
        key, separator, value = item.partition("=")
        if separator and key.strip() and value.strip():
            mapping[key.strip().lower()] = value.strip()
    return mapping


@dataclass(frozen=True)
class MediaAutomationConfig:
    enabled: bool
    poll_seconds: float
    debounce_seconds: float
    jellyfin_delay_seconds: float
    max_rclone_retries: int
    max_mount_retries: int
    max_jellyfin_retries: int
    history_limit: int
    state_path: Path
    mount_path: str
    rclone_refresh_mode: str
    rclone_rc_refresh_url: str
    rclone_rc_refresh_dir: str
    rclone_systemd_unit: str
    rclone_systemd_restart_cmd: str
    jellyfin_api_url: str
    jellyfin_api_key: str
    jellyfin_library_map: dict[str, str]
    jellyfin_global_fallback: bool
    rclone_rc_timeout_seconds: float = 20.0
    # Automatic organization of just-completed torrents (see auto_organize).
    # Disabled by default; existing constructions without these fields keep
    # working because every field has a default.
    auto_organize_enabled: bool = False
    auto_organize_qbit_root: str = ""
    auto_organize_recheck: bool = False
    auto_organize_verify_timeout_seconds: float = 180.0
    auto_organize_verify_poll_seconds: float = 2.0
    auto_organize_resume_timeout_seconds: float = 30.0
    auto_organize_inventory_retry_delay_seconds: float = 2.0
    auto_organize_targeted_inventory_enabled: bool = True
    auto_organize_adaptive_poll_enabled: bool = True
    auto_organize_prepare_concurrency: int = 3
    auto_organize_rclone_concurrency: int = 2
    auto_organize_inventory_concurrency: int = 2
    auto_organize_preanalysis_enabled: bool = False
    auto_organize_preanalysis_threshold: float = 0.95
    automation_metrics_path: Path | None = None
    automation_metrics_retention_days: int = 90
    auto_organize_manifest_index_enabled: bool = False


def build_media_automation_config() -> MediaAutomationConfig:
    return MediaAutomationConfig(
        enabled=MEDIA_AUTOMATION_ENABLED,
        poll_seconds=max(1.0, MEDIA_AUTOMATION_POLL_SECONDS),
        debounce_seconds=max(0.0, MEDIA_AUTOMATION_DEBOUNCE_SECONDS),
        jellyfin_delay_seconds=max(0.0, MEDIA_AUTOMATION_JELLYFIN_DELAY_SECONDS),
        max_rclone_retries=max(1, MEDIA_AUTOMATION_MAX_RCLONE_RETRIES),
        max_mount_retries=max(1, MEDIA_AUTOMATION_MAX_MOUNT_RETRIES),
        max_jellyfin_retries=max(1, MEDIA_AUTOMATION_MAX_JELLYFIN_RETRIES),
        history_limit=max(10, MEDIA_AUTOMATION_HISTORY_LIMIT),
        state_path=MEDIA_AUTOMATION_STATE_PATH,
        mount_path=MEDIA_MOUNT_PATH,
        rclone_refresh_mode=RCLONE_REFRESH_MODE,
        rclone_rc_refresh_url=RCLONE_RC_REFRESH_URL,
        rclone_rc_refresh_dir=RCLONE_RC_REFRESH_DIR,
        rclone_rc_timeout_seconds=max(1.0, RCLONE_RC_TIMEOUT_SECONDS),
        rclone_systemd_unit=os.getenv("TORRENT_PANEL_RCLONE_SYSTEMD_UNIT", ""),
        rclone_systemd_restart_cmd=RCLONE_SYSTEMD_RESTART_CMD,
        jellyfin_api_url=JELLYFIN_API_URL.rstrip("/"),
        jellyfin_api_key=JELLYFIN_API_KEY,
        jellyfin_library_map=parse_category_library_map(JELLYFIN_LIBRARY_MAP),
        jellyfin_global_fallback=JELLYFIN_GLOBAL_FALLBACK,
        auto_organize_enabled=AUTO_ORGANIZE_ENABLED,
        auto_organize_qbit_root=QBIT_SAVE_PATH,
        auto_organize_recheck=ORGANIZER_RECHECK_ENABLED,
        auto_organize_verify_timeout_seconds=max(0.0, AUTO_ORGANIZE_VERIFY_TIMEOUT_SECONDS),
        auto_organize_verify_poll_seconds=max(0.1, AUTO_ORGANIZE_VERIFY_POLL_SECONDS),
        auto_organize_resume_timeout_seconds=max(0.0, AUTO_ORGANIZE_RESUME_TIMEOUT_SECONDS),
        auto_organize_inventory_retry_delay_seconds=max(
            0.0, AUTO_ORGANIZE_INVENTORY_RETRY_DELAY_SECONDS
        ),
        auto_organize_targeted_inventory_enabled=AUTO_ORGANIZE_TARGETED_INVENTORY_ENABLED,
        auto_organize_adaptive_poll_enabled=AUTO_ORGANIZE_ADAPTIVE_POLL_ENABLED,
        auto_organize_prepare_concurrency=max(1, min(8, AUTO_ORGANIZE_PREPARE_CONCURRENCY)),
        auto_organize_rclone_concurrency=max(1, min(8, AUTO_ORGANIZE_RCLONE_CONCURRENCY)),
        auto_organize_inventory_concurrency=max(1, min(8, AUTO_ORGANIZE_INVENTORY_CONCURRENCY)),
        auto_organize_preanalysis_enabled=AUTO_ORGANIZE_PREANALYSIS_ENABLED,
        auto_organize_preanalysis_threshold=max(
            0.5, min(1.0, AUTO_ORGANIZE_PREANALYSIS_THRESHOLD)
        ),
        auto_organize_manifest_index_enabled=AUTO_ORGANIZE_MANIFEST_INDEX_ENABLED,
        automation_metrics_path=AUTOMATION_METRICS_STATE_PATH,
        automation_metrics_retention_days=max(1, AUTOMATION_METRICS_RETENTION_DAYS),
    )


class MediaAutomationError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.public_message = sanitize_error_message(message)


class MediaAutomationManager:
    def __init__(
        self,
        qbit: QBittorrentClient,
        config: MediaAutomationConfig,
        *,
        organize_lock: asyncio.Lock | None = None,
        metadata_resolver: Any | None = None,
        inventory_cache: Any | None = None,
        processing: ProcessingProgressRegistry | None = None,
    ) -> None:
        self._qbit = qbit
        self._config = config
        self._processing = processing if processing is not None else ProcessingProgressRegistry()
        # Shared with the manual organizer so an automatic run can never race
        # a manual « Ranger la bibliothèque ». Optional for older callers.
        self._organize_lock = organize_lock if organize_lock is not None else asyncio.Lock()
        self._metadata_resolver = metadata_resolver
        self._inventory_cache = inventory_cache
        self._processed_hashes: dict[str, dict[str, Any]] = {}
        self._history: list[dict[str, Any]] = []
        _metrics_path = getattr(config, "automation_metrics_path", None) or (config.state_path.parent / "automation-metrics-state.json")
        self._automation_metrics = AutomationMetricsStore(_metrics_path, retention_days=int(getattr(config, "automation_metrics_retention_days", 90) or 90))
        self._history_revision_cache: tuple[str, tuple[str, ...]] | None = None
        self._known_completion: dict[str, bool] = {}
        # Every hash ever observed by this manager instance. Unlike
        # _known_completion it is NOT pruned when a torrent temporarily
        # disappears from a poll, so a reappearing old torrent can never be
        # mistaken for a brand-new download (see observe_torrents).
        self._seen_hashes: set[str] = set()
        # Wall-clock start of this manager (refreshed in start()). Used to
        # tell a completion that happened after startup from backlog whose
        # completionOn predates it.
        self._started_at = time.time()
        self._pending_hashes: set[str] = set()
        self._pending_torrents: dict[str, dict[str, Any]] = {}
        self._pending_since: float | None = None
        self._lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._monitor_task: asyncio.Task[None] | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._bootstrapped = False
        self._latest_notification: dict[str, Any] | None = None
        self._inventory_semaphore = asyncio.Semaphore(
            max(
                1,
                min(
                    8,
                    int(getattr(config, "auto_organize_inventory_concurrency", 2) or 2),
                ),
            )
        )
        self._rclone_semaphore = asyncio.Semaphore(
            max(
                1,
                min(
                    8,
                    int(getattr(config, "auto_organize_rclone_concurrency", 2) or 2),
                ),
            )
        )
        self._rclone_inflight: dict[tuple[Any, ...], asyncio.Task[Any]] = {}
        self._rclone_http_client: httpx.AsyncClient | None = None

    def _publish_progress(self, torrent_hash: str, stage: str, **extra: Any) -> None:
        """Publish a processing stage; telemetry must never break the workflow."""
        try:
            self._processing.publish(str(torrent_hash or "").lower(), stage, **extra)
        except Exception:
            logger.debug("media automation: processing publish failed", exc_info=True)

    def processing_snapshot(self) -> dict[str, Any]:
        return self._processing.snapshot()

    def _history_revision(self) -> str:
        """Stable revision over retained terminal entries only.

        Active entries and their progression never change this value, so
        SSE clients do not refetch the full history on every stage. The
        hash is over the retained terminal entries in order; a cached
        value is reused while the tuple of terminal entry ids and their
        updatedAt/state fingerprints is unchanged. No counter is mixed
        in: identical terminal content always yields the same revision.
        """
        retained_terminal = [
            entry
            for entry in self._history[: self._config.history_limit]
            if str(entry.get("state") or "") in TERMINAL_ENTRY_STATES
        ]
        cache_key = tuple(
            (str(entry.get("id") or ""), str(entry.get("updatedAt") or ""), str(entry.get("state") or ""))
            for entry in retained_terminal
        )
        cached = self._history_revision_cache
        if cached is not None and cached[0] is not None and cache_key == cached[1]:
            return cached[0]
        payload = json.dumps(
            retained_terminal,
            ensure_ascii=False,
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        )
        digest = hashlib.sha256(payload.encode('utf-8')).hexdigest()[:32]
        self._history_revision_cache = (digest, cache_key)
        return digest

    def _touch_history_revision(self, entry: dict[str, Any] | None = None) -> None:
        # Terminal content is hashed on read; invalidation is only needed
        # when a retained terminal entry may have been rewritten in place
        # without its updatedAt/state changing. Active-only mutations
        # keep the cached revision untouched (next read reuses the cache
        # because terminal ids/updatedAt/state are unchanged).
        if entry is not None and str(entry.get("state") or "") not in TERMINAL_ENTRY_STATES:
            return
        self._history_revision_cache = None

    def _trim_history(self) -> None:
        """Drop entries beyond the retention limit and note the change."""
        if len(self._history) > self._config.history_limit:
            del self._history[self._config.history_limit :]
            self._touch_history_revision()

    def _bind_processing_entry(self, torrent_hash: str, entry_id: str) -> None:
        """Bind the live run to its history entry; telemetry never breaks."""
        try:
            self._processing.bind_entry(str(torrent_hash or "").lower(), str(entry_id or ""))
        except Exception:
            logger.debug("media automation: processing bind failed", exc_info=True)

    def _copy_processing_measures(self, entry: dict[str, Any], record: dict[str, Any]) -> float | None:
        """Persist the latest registry measures on the history entry (Lot 3).

        Called before the terminal publication below and again after it, so
        the saved entry always carries the final durations/chronology —
        including on the error paths that close through here.
        """
        entry["processing"] = {
            "stage": record.get("stage"),
            "status": record.get("status"),
            "runId": record.get("runId"),
            "entryId": record.get("entryId") or entry.get("id"),
            "startedAt": record.get("startedAt"),
            "finishedAt": record.get("finishedAt"),
            "durationSeconds": record.get("durationSeconds"),
            "stageDurations": dict(record.get("stageDurations") or {}),
            "stages": list(record.get("stages") or []),
            "failedStage": record.get("failedStage"),
            "reason": record.get("reason"),
            "code": record.get("code"),
            "stageLabel": record.get("stageLabel"),
            "stageStartedAt": record.get("stageStartedAt"),
            "activeStages": list(record.get("activeStages") or []),
            "attempt": record.get("attempt"),
            "maxAttempts": record.get("maxAttempts"),
            "destinationLabel": record.get("destinationLabel"),
            "name": record.get("name"),
            "events": [dict(event) for event in (record.get("events") or []) if isinstance(event, dict)],
            "eventsTruncated": bool(record.get("eventsTruncated")),
        }
        # Preserve the historical raw value (float or None) for existing
        # consumers of snapshot()/organize timings.
        workflow_duration = record.get("durationSeconds")
        entry["processing"]["workflowDurationSeconds"] = workflow_duration
        organize_step = entry.get("organize")
        if isinstance(organize_step, dict):
            organize_step["workflowDurationSeconds"] = workflow_duration
        self._touch_history_revision(entry)
        return workflow_duration if isinstance(workflow_duration, (int, float)) else None

    def _close_processing_records(self, entries: list[dict[str, Any]]) -> None:
        """Guarantee no record stays active when a workflow exits.

        Terminal entries keep their outcome; an entry whose automatic
        organization was skipped keeps that skipped status and reason even
        when later workflow steps (refresh, Jellyfin…) succeeded.
        """
        for entry in entries:
            torrent_hash = str(entry.get("torrentHash") or "").lower()
            record = self._processing.get(torrent_hash)
            if record:
                workflow_duration = self._copy_processing_measures(entry, record)
                # Compact end-of-workflow synthesis (one INFO line/entry).
                _org = entry.get("organize") if isinstance(entry.get("organize"), dict) else {}
                logger.info(
                    "media-workflow[%s]: phase=workflow-completed state=%s "
                    "workflow_seconds=%s time_to_seed_seconds=%s "
                    "detection_to_seed_seconds=%s",
                    torrent_hash[:8],
                    entry.get("state") or record.get("status"),
                    workflow_duration,
                    _org.get("timeToSeedSeconds"),
                    _org.get("detectionToSeedSeconds"),
                )
            if not record or record.get("status") != "active":
                if record is None:
                    self._touch_history_revision(entry)
                try:
                    if str(entry.get("state") or "") in TERMINAL_ENTRY_STATES:
                        self._automation_metrics.record_entry(entry)
                except Exception:
                    logger.debug("automation metric record failed", exc_info=True)
                continue
            organize = entry.get("organize") if isinstance(entry.get("organize"), dict) else {}
            state = str(entry.get("state") or "")
            if organize.get("organizeStatus") == "skipped" and state not in {"failed", "partial_failure"}:
                skipped_stage = organize.get("failedStage")
                self._publish_progress(
                    torrent_hash,
                    "skipped",
                    reason=str(organize.get("result") or record.get("reason") or ""),
                    code=str(organize.get("code") or ""),
                    failed_stage=str(skipped_stage) if skipped_stage else None,
                )
            elif state == "failed":
                self._publish_progress(
                    torrent_hash,
                    "failed",
                    reason=str(entry.get("errorMessage") or record.get("reason") or ""),
                    code=str(record.get("code") or ""),
                )
            elif state == "partial_failure":
                self._publish_progress(
                    torrent_hash,
                    "partial_failure",
                    reason=str(entry.get("errorMessage") or record.get("reason") or ""),
                    code=str(record.get("code") or ""),
                )
            else:
                self._publish_progress(
                    torrent_hash,
                    "completed",
                    reason="Traitement terminé.",
                )
            # Recopy final measures after the terminal publication so the
            # persisted entry (saved by the caller) is not left with the
            # pre-close active snapshot.
            final_record = self._processing.get(torrent_hash)
            if final_record:
                self._copy_processing_measures(entry, final_record)
            else:
                self._touch_history_revision(entry)
            try:
                if str(entry.get("state") or "") in TERMINAL_ENTRY_STATES:
                    self._automation_metrics.record_entry(entry)
            except Exception:
                logger.debug("automation metric record failed", exc_info=True)

    async def start(self) -> None:
        self._load_state()
        if not self._config.enabled:
            return
        self._started_at = time.time()
        await self.bootstrap()
        if self._pending_hashes:
            # Restored from a previous run: process after the usual debounce
            # instead of waiting for an unrelated future completion.
            if self._pending_since is None:
                self._pending_since = time.monotonic()
            self._wake_event.set()
        self._monitor_task = asyncio.create_task(self._monitor_loop(), name="torrent-panel-media-monitor")
        self._worker_task = asyncio.create_task(self._worker_loop(), name="torrent-panel-media-worker")

    async def stop(self) -> None:
        for task in (self._monitor_task, self._worker_task):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._monitor_task = None
        self._worker_task = None
        if self._rclone_http_client is not None:
            client = self._rclone_http_client
            self._rclone_http_client = None
            with contextlib.suppress(Exception):
                await client.aclose()
        # No stuck indicator after a restart: restored pending torrents are
        # republished as queued when the manager starts again.
        self._processing.interrupt_active("Traitement interrompu par l'arrêt du service.")
        self._automation_metrics.flush()
        self._save_state()

    async def bootstrap(self) -> None:
        if self._bootstrapped:
            return
        try:
            torrents = await self._qbit.torrents()
        except QbitError as exc:
            logger.warning("Media automation bootstrap skipped: %s", exc.code)
            return
        self.observe_torrents(torrents, allow_enqueue=False)
        self._bootstrapped = True

    def _load_state(self) -> None:
        try:
            payload = json.loads(self._config.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.warning("Unable to read media automation state: %s", exc.__class__.__name__)
            return
        if isinstance(payload, dict):
            processed = payload.get("processed")
            history = payload.get("history")
            pending = payload.get("pending")
            if isinstance(processed, dict):
                self._processed_hashes = {str(key): value for key, value in processed.items() if isinstance(value, dict)}
            if isinstance(history, list):
                loaded = [item for item in history if isinstance(item, dict)]
                # Entries are inserted at the head (insert(0)) so the head is
                # the most recent end: keep the head on load/save. (The
                # former tail slices kept the oldest entries instead.)
                # Order defensively by last update (stable for ties) so
                # files written by the former tail-slice code still read
                # newest-first; no entry is dropped beyond the limit.
                loaded.sort(
                    key=lambda item: str(item.get("updatedAt") or item.get("completedAt") or ""),
                    reverse=True,
                )
                self._history = loaded[: self._config.history_limit]
                self._touch_history_revision()
                for entry in self._history:
                    if str(entry.get("state") or "") in ACTIVE_ENTRY_STATES:
                        # Cut off by a restart mid-workflow: surface it as
                        # interrupted instead of eternally "pending". It is
                        # never relaunched here to rebuild its history;
                        # pending hashes without an entry keep their own
                        # restored-queue behaviour in start().
                        entry["state"] = "interrupted"
                        entry["stateLabel"] = "Interrompu"
                        if not str(entry.get("errorMessage") or "").strip():
                            entry["errorMessage"] = "Traitement interrompu par le redémarrage du service."
                        entry["retry"] = {"full": True, "jellyfin": False}
            try:
                self._automation_metrics.observe_entries(self._history, seed=not self._automation_metrics.seeded)
            except Exception:
                logger.debug("automation metrics seed failed", exc_info=True)
            if isinstance(pending, dict):
                # Torrents enqueued before a restart keep their pending
                # snapshot (taken at completion detection) so the workflow,
                # including automatic organization, still runs for them.
                self._pending_hashes = {
                    str(key).lower()
                    for key, value in pending.items()
                    if isinstance(value, dict) and str(key)
                }
                self._pending_torrents = {
                    str(key).lower(): dict(value)
                    for key, value in pending.items()
                    if isinstance(value, dict) and str(key)
                }
                for pending_hash, pending_torrent in self._pending_torrents.items():
                    self._publish_progress(
                        pending_hash,
                        "queued",
                        name=str(pending_torrent.get("name") or "") or None,
                    )

    def _save_state(self) -> None:
        payload = {
            "processed": self._processed_hashes,
            "history": self._history[: self._config.history_limit],
            "pending": {
                torrent_hash: self._pending_torrents[torrent_hash]
                for torrent_hash in self._pending_hashes
                if torrent_hash in self._pending_torrents
            },
        }
        try:
            self._config.state_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self._config.state_path.with_suffix(".tmp")
            temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temp_path.replace(self._config.state_path)
        except OSError as exc:
            logger.warning("Unable to persist media automation state: %s", exc.__class__.__name__)
            raise MediaAutomationError("La persistance de l'automatisation medias est indisponible.") from exc

    def observe_external_snapshot(self, torrents: list[dict]) -> list[str]:
        if not self._config.enabled:
            return []
        return self.observe_torrents(torrents, allow_enqueue=True)

    def observe_torrents(self, torrents: list[dict[str, Any]], *, allow_enqueue: bool) -> list[str]:
        completed_now: list[str] = []
        current_hashes = set()
        for torrent in torrents:
            torrent_hash = str(torrent.get("hash") or "").lower()
            if not torrent_hash:
                continue
            current_hashes.add(torrent_hash)
            completed = float(torrent.get("progress") or 0) >= 1 or int(torrent.get("completionOn") or 0) > 0
            previous = self._known_completion.get(torrent_hash)
            self._known_completion[torrent_hash] = completed
            seen_before = torrent_hash in self._seen_hashes
            self._seen_hashes.add(torrent_hash)
            if not allow_enqueue:
                continue
            # A hash first seen already-completed after a successful bootstrap
            # baseline was added and finished between two polls: that is a
            # real completion, not backlog (backlog hashes are baselined by
            # bootstrap itself before the monitor loop starts). Two guards
            # keep an old torrent that was merely absent from one poll (its
            # _known_completion entry is pruned below) from looking new:
            # it must never have been seen before by this manager, and its
            # completionOn must not predate the manager's start (with a
            # small tolerance for clock skew / poll cadence between the
            # seedbox clock reporting completionOn and this process).
            try:
                completion_on = int(torrent.get("completionOn") or 0)
            except (TypeError, ValueError):
                completion_on = 0
            freshness_tolerance = max(self._config.poll_seconds * 2.0, 60.0)
            fresh_completion = (
                completion_on > 0 and completion_on >= self._started_at - freshness_tolerance
            )
            newly_seen_completed = (
                previous is None
                and completed
                and self._bootstrapped
                and not seen_before
                and fresh_completion
            )
            if previous is None and not newly_seen_completed:
                continue
            if completed and (previous is False or newly_seen_completed) and torrent_hash not in self._processed_hashes:
                completed_now.append(torrent_hash)
                self._processed_hashes[torrent_hash] = {
                    "completedAt": now_iso(),
                    "name": str(torrent.get("name") or "Torrent"),
                }
                self._pending_hashes.add(torrent_hash)
                self._pending_torrents[torrent_hash] = dict(torrent)
                if self._pending_since is None:
                    self._pending_since = time.monotonic()
                # Visible from the detection instant, debounce included.
                self._publish_progress(
                    torrent_hash,
                    "queued",
                    name=str(torrent.get("name") or "") or None,
                )
        for stale_hash in list(self._known_completion.keys()):
            if stale_hash not in current_hashes:
                del self._known_completion[stale_hash]
        if allow_enqueue and not self._bootstrapped:
            # First successful poll after a failed bootstrap: this snapshot is
            # the baseline, so nothing in it counts as a new completion.
            self._bootstrapped = True
        if completed_now:
            self._save_state()
            self._wake_event.set()
        return completed_now

    async def _monitor_loop(self) -> None:
        while True:
            try:
                torrents = await self._qbit.torrents()
                completed = self.observe_torrents(torrents, allow_enqueue=True)
                if completed:
                    logger.info("Media automation: %d torrent(s) terminé(s) mis en file.", len(completed))
            except QbitError as exc:
                logger.warning("Media automation poll failed: %s", exc.code)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Media automation poll crashed")
            await asyncio.sleep(self._config.poll_seconds)

    async def _worker_loop(self) -> None:
        while True:
            await self._wake_event.wait()
            self._wake_event.clear()
            debounce = self._config.debounce_seconds
            remaining = (
                debounce
                if self._pending_since is None
                else max(0.0, debounce - (time.monotonic() - self._pending_since))
            )
            await asyncio.sleep(remaining)
            try:
                await self.process_pending_batch()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Media automation worker crashed")

    async def process_pending_batch(self) -> list[dict[str, Any]]:
        async with self._lock:
            hashes = list(self._pending_hashes)
            if not hashes:
                return []
            self._pending_since = None
            self._pending_hashes.clear()
            batch_torrents = [self._pending_torrents.pop(item) for item in hashes if item in self._pending_torrents]
            entries = [self._create_history_entry(torrent) for torrent in batch_torrents]
            snapshots_by_hash = {
                str(torrent.get("hash") or "").lower(): dict(torrent) for torrent in batch_torrents
            }
            refresh_dirs = self._refresh_dirs_for_torrents(batch_torrents)
            logger.info("Media automation: workflow lancé pour %d torrent(s), refresh dirs=%s", len(entries), refresh_dirs or ["(racine)"])
            try:
                await self._run_full_workflow(entries, refresh_dirs, snapshots_by_hash=snapshots_by_hash)
            except asyncio.CancelledError:
                for entry in entries:
                    if entry.get("state") not in {"completed", "failed", "partial_failure"}:
                        entry["errorMessage"] = "Traitement interrompu."
                        entry["retry"] = {"full": True, "jellyfin": False}
                        self._update_entry_state(entry, "failed", "Échec définitif")
                self._close_processing_records(entries)
                raise
            except Exception as exc:
                # A workflow crash must never leave a stuck processing
                # indicator (or an eternally "pending" history entry), but
                # entries that already reached a terminal outcome keep it.
                logger.exception("Media automation: workflow crashed")
                message = sanitize_error_message(str(exc))
                for entry in entries:
                    if entry.get("state") in {"completed", "failed", "partial_failure"}:
                        continue
                    entry["errorMessage"] = message
                    entry["retry"] = {"full": True, "jellyfin": False}
                    self._update_entry_state(entry, "failed", "Échec définitif")
                self._close_processing_records(entries)
            self._save_state()
            return entries

    def _create_history_entry(self, torrent: dict[str, Any]) -> dict[str, Any]:
        completed_at = int(torrent.get("completionOn") or 0)
        entry = {
            "id": secrets.token_hex(8),
            "torrentHash": str(torrent.get("hash") or "").lower(),
            "torrentName": str(torrent.get("name") or "Torrent"),
            "category": str(torrent.get("category") or ""),
            "savePath": str(torrent.get("savePath") or torrent.get("save_path") or ""),
            "completedAt": datetime.fromtimestamp(completed_at, tz=UTC).isoformat() if completed_at > 0 else now_iso(),
            "state": "pending",
            "stateLabel": "En attente",
            "organize": {"status": "pending", "result": "En attente"},
            "rclone": {"status": "pending", "result": "En attente"},
            "mount": {"status": "pending", "result": "En attente"},
            "jellyfin": {"status": "pending", "result": "En attente", "library": self._library_for_category(str(torrent.get("category") or ""))},
            "errorMessage": "",
            "updatedAt": now_iso(),
            "retry": {"full": False, "jellyfin": False},
        }
        self._history.insert(0, entry)
        self._touch_history_revision(entry)
        self._trim_history()
        # The hash-keyed live run may predate this entry (published at
        # detection); bind it to the entry id without changing its run id.
        self._bind_processing_entry(entry["torrentHash"], str(entry.get("id") or ""))
        return entry

    def _set_notification(self, message: str, severity: str = "info", *, entry_id: str | None = None) -> None:
        self._latest_notification = {
            "message": message,
            "severity": severity,
            "entryId": entry_id,
            "date": now_iso(),
        }

    def _update_entry_state(self, entry: dict[str, Any], state: str, label: str) -> None:
        entry["state"] = state
        entry["stateLabel"] = label
        entry["updatedAt"] = now_iso()
        self._touch_history_revision(entry)

    def _mark_step(self, entry: dict[str, Any], step: str, status: str, result: str, **extra: Any) -> None:
        entry[step] = {"status": status, "result": sanitize_error_message(result), **extra}
        entry["updatedAt"] = now_iso()
        self._touch_history_revision(entry)

    def _library_for_category(self, category: str) -> str:
        return self._config.jellyfin_library_map.get(category.strip().lower(), "")

    def _refresh_dirs_for_torrents(self, torrents: list[dict[str, Any]]) -> list[str]:
        mount_path = posixpath.normpath(str(self._config.mount_path).replace(os.sep, "/"))
        dirs: list[str] = []
        for torrent in torrents:
            save_path = str(torrent.get("savePath") or torrent.get("save_path") or "").strip()
            if not save_path:
                continue
            normalized = posixpath.normpath(save_path.replace(os.sep, "/"))
            try:
                relative = posixpath.relpath(normalized, mount_path)
            except ValueError:
                continue
            if relative == "." or relative.startswith("../") or posixpath.isabs(relative):
                continue
            dirs.append(relative)
        return sorted(set(dirs))

    @staticmethod
    def _organize_failure(entry: dict[str, Any]) -> str:
        """Return the recorded automatic-organization failure reason, if any."""
        step = entry.get("organize")
        if not isinstance(step, dict):
            return ""
        if step.get("status") == "failed" or step.get("organizeStatus") in {"failed", "partial_failure"}:
            return str(step.get("result") or "Rangement automatique en échec.")
        return ""

    async def _attempt_organize(
        self,
        entries: list[dict[str, Any]],
        snapshots_by_hash: dict[str, dict[str, Any]] | None = None,
        *,
        allow_auto_organize: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Run the automatic organization once per entry, isolated per torrent.

        Never called from a manual retry: ``allow_auto_organize=False`` keeps
        any terminal organize outcome untouched and only marks still-pending
        steps as skipped. Returns the per-entry organize results keyed by
        history entry id, so the workflow can tell entries whose content was
        already refreshed (source parent + destination, inside the wrapper)
        from entries still needing a targeted rclone refresh.
        """
        results_by_entry: dict[str, dict[str, Any]] = {}
        if not allow_auto_organize:
            for entry in entries:
                step = entry.get("organize")
                if isinstance(step, dict) and step.get("status") in {"success", "failed", "skipped"}:
                    continue
                self._mark_step(
                    entry,
                    "organize",
                    "skipped",
                    "Rangement automatique non relancé lors d'un retry manuel.",
                )
                self._publish_progress(str(entry.get("torrentHash") or ""), "refreshing_source")
            return results_by_entry
        if not self._config.auto_organize_enabled:
            for entry in entries:
                self._mark_step(entry, "organize", "skipped", "Rangement automatique désactivé.")
                self._publish_progress(str(entry.get("torrentHash") or ""), "refreshing_source")
            return results_by_entry

        semaphore = asyncio.Semaphore(
            max(
                1,
                min(
                    8,
                    int(getattr(self._config, "auto_organize_prepare_concurrency", 3) or 3),
                ),
            )
        )

        async def organize_one(entry: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            async with semaphore:
                torrent_hash = str(entry.get("torrentHash") or "").lower()
                self._update_entry_state(entry, "organizing", "Rangement automatique")
                try:
                    result = await organize_completed_torrent(
                        self._qbit,
                        torrent_hash,
                        snapshot_torrent=(snapshots_by_hash or {}).get(torrent_hash),
                        organize_lock=self._organize_lock,
                        qbit_root=self._config.auto_organize_qbit_root,
                        mount_root=self._config.mount_path,
                        inventory_cache=self._inventory_cache,
                        metadata_resolver=self._metadata_resolver,
                        recheck=self._config.auto_organize_recheck,
                        refresh_rclone=self.refresh_rclone,
                        verify_timeout_seconds=self._config.auto_organize_verify_timeout_seconds,
                        verify_poll_seconds=self._config.auto_organize_verify_poll_seconds,
                        resume_timeout_seconds=self._config.auto_organize_resume_timeout_seconds,
                        inventory_retry_delay_seconds=getattr(
                            self._config, "auto_organize_inventory_retry_delay_seconds", 2.0
                        ),
                        progress_callback=self._processing.publish,
                        targeted_inventory_enabled=getattr(
                            self._config, "auto_organize_targeted_inventory_enabled", True
                        ),
                        adaptive_poll_enabled=getattr(
                            self._config, "auto_organize_adaptive_poll_enabled", True
                        ),
                        inventory_semaphore=self._inventory_semaphore,
                        rclone_semaphore=self._rclone_semaphore,
                        detection_mono=self._processing.started_monotonic(torrent_hash),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # isolate: one torrent never breaks the batch
                    logger.exception("Media automation: auto-organize crashed for %s", torrent_hash[:8])
                    result = {
                        "status": "failed",
                        "reason": sanitize_error_message(str(exc)),
                        "code": "unexpected_error",
                    }
                status = str(result.get("status") or "failed")
                step_status = {"organized": "success", "already_organized": "success", "skipped": "skipped"}.get(
                    status, "failed"
                )
                extra = {
                    "organizeStatus": status,
                    "code": str(result.get("code") or ""),
                    "targetPath": str(result.get("targetPath") or ""),
                    "moveConfirmed": result.get("moveConfirmed") is True,
                    "postRefreshOk": result.get("postRefreshOk") is True,
                }
                for timing_field in (
                    "timeToSeedSeconds",
                    "resumeDurationSeconds",
                    "refreshDurationSeconds",
                    "totalDurationSeconds",
                    "detectionToSeedSeconds",
                    "pausedDurationSeconds",
                    "lockWaitSeconds",
                    "lockHeldSeconds",
                    "preparationSeconds",
                    "lockedRevalidationSeconds",
                    "organizationDurationSeconds",
                    "workflowDurationSeconds",
                    "sourceParentSeconds",
                    "sourceChildSeconds",
                    "destinationBeforeSeconds",
                    "destinationAfterSeconds",
                    "sourceCleanupSeconds",
                    "destinationRefreshSeconds",
                    "sourceCleanupRefreshSeconds",
                    "destRefreshSeconds",
                    "destinationRevalidationSeconds",
                    "inventoryScanSeconds",
                    "inventorySemaphoreWaitSeconds",
                    "metadataPrewarmSeconds",
                    "jellyfinMetadataSeconds",
                    "tmdbMetadataSeconds",
                    "metadataSemaphoreWaitSeconds",
                    "planBuildSeconds",
                    "auditSeconds",
                    "rcloneCoalescedCalls",
                    "rclonePhysicalCalls",
                    "rclonePhysicalSeconds",
                    "rcloneSemaphoreWaitSeconds",
                    "rcloneRetrySleepSeconds",
                    "rcloneFollowerWaitSeconds",
                    "rcloneLogicalCalls",
                    "scanSeconds",
                    "prewarmSeconds",
                    "pauseRequestSeconds",
                    "pauseConfirmationWaitSeconds",
                    "preparationInventoryScanSeconds",
                    "preparationMetadataPrewarmSeconds",
                    "preparationPlanBuildSeconds",
                    "preparationInventorySemaphoreWaitSeconds",
                    "preparationJellyfinMetadataSeconds",
                    "preparationTmdbMetadataSeconds",
                    "preparationMetadataSemaphoreWaitSeconds",
                    "preparationDestinationRevalidationSeconds",
                    "preparationRetryInventoryScanSeconds",
                    "preparationRetryMetadataPrewarmSeconds",
                    "preparationRetryPlanBuildSeconds",
                    "preparationRetryInventorySemaphoreWaitSeconds",
                    "preparationRetryJellyfinMetadataSeconds",
                    "preparationRetryTmdbMetadataSeconds",
                    "preparationRetryMetadataSemaphoreWaitSeconds",
                    "revalidationInventoryScanSeconds",
                    "revalidationMetadataPrewarmSeconds",
                    "revalidationPlanBuildSeconds",
                    "revalidationInventorySemaphoreWaitSeconds",
                    "revalidationJellyfinMetadataSeconds",
                    "revalidationTmdbMetadataSeconds",
                    "revalidationMetadataSemaphoreWaitSeconds",
                    "revalidationDestinationRevalidationSeconds",
                ):
                    timing_value = result.get(timing_field)
                    if (
                        isinstance(timing_value, (int, float))
                        and not isinstance(timing_value, bool)
                        and math.isfinite(float(timing_value))
                    ):
                        extra[timing_field] = timing_value
                if isinstance(result.get("metadataCacheOutcome"), str):
                    extra["metadataCacheOutcome"] = result["metadataCacheOutcome"]
                for outcome_field in (
                    "preparationMetadataCacheOutcome",
                    "preparationRetryMetadataCacheOutcome",
                    "revalidationMetadataCacheOutcome",
                ):
                    if isinstance(result.get(outcome_field), str):
                        extra[outcome_field] = result[outcome_field]
                if isinstance(result.get("pausedDurationComplete"), bool):
                    extra["pausedDurationComplete"] = result["pausedDurationComplete"]
                for dict_field in (
                    "renameMetrics",
                    "qbitRequestCounts",
                    "rcloneRequestCounts",
                ):
                    if isinstance(result.get(dict_field), dict):
                        extra[dict_field] = dict(result[dict_field])
                message = sanitize_error_message(str(result.get("reason") or "Rangement automatique terminé."))
                self._mark_step(entry, "organize", step_status, message, **extra)
                if status == "skipped":
                    # Remember where the skip happened so the final processing
                    # record (published after the Jellyfin scan) can preserve
                    # both the skipped status and its exact reason.
                    skipped_record = self._processing.get(torrent_hash)
                    if skipped_record and skipped_record.get("failedStage"):
                        organize_step = entry.get("organize")
                        if isinstance(organize_step, dict):
                            organize_step["failedStage"] = skipped_record["failedStage"]
                kind = str(result.get("kind") or "")
                category_by_kind = {"film": "Films", "series": "Series", "game": "Jeux", "book": "Livres"}
                if category_by_kind.get(kind):
                    # The torrent may have been reclassified (e.g. initial qbit
                    # category « films » but organized as a series): the Jellyfin
                    # scan must target the library of where the content landed.
                    jellyfin_step = entry.get("jellyfin")
                    if not isinstance(jellyfin_step, dict):
                        jellyfin_step = {}
                        entry["jellyfin"] = jellyfin_step
                    jellyfin_step["library"] = self._library_for_category(category_by_kind[kind])
                    self._touch_history_revision(entry)
                if status in {"organized", "already_organized"}:
                    # The wrapper closed its sub-steps; the wider workflow
                    # continues with the destination refresh (when not already
                    # confirmed) and then the Jellyfin scan.
                    self._publish_progress(
                        torrent_hash,
                        "jellyfin" if result.get("postRefreshOk") is True else "refreshing_destination",
                    )
                if status in {"failed", "partial_failure"}:
                    entry["errorMessage"] = message
                return str(entry.get("id") or ""), result

        gathered = (
            await asyncio.gather(*(organize_one(entry) for entry in entries)) if entries else []
        )
        results_by_entry = {entry_id: result for entry_id, result in gathered}
        organize_failed = any(
            str(result.get("status") or "failed") in {"failed", "partial_failure"}
            for _, result in gathered
        )
        if organize_failed:
            self._set_notification(
                "Rangement automatique en échec — intervention manuelle requise",
                "warning",
                entry_id=entries[0]["id"],
            )
        return results_by_entry

    def _parent_refresh_dirs(
        self,
        entries: list[dict[str, Any]],
        snapshots_by_hash: dict[str, dict[str, Any]] | None,
    ) -> list[str]:
        """Non-recursive parent dirs for entries with no targeted refresh dir."""
        dirs: set[str] = set()
        for entry in entries:
            snapshot = (snapshots_by_hash or {}).get(str(entry.get("torrentHash") or "").lower()) or {}
            save_path = str(snapshot.get("savePath") or entry.get("savePath") or "")
            if not save_path:
                continue
            target = _mount_relative_dir(
                save_path, self._config.auto_organize_qbit_root, self._config.mount_path
            )
            parent = target.rsplit("/", 1)[0] if "/" in target else target
            if parent:
                dirs.add(parent)
        return sorted(dirs)

    async def _run_full_workflow(
        self,
        entries: list[dict[str, Any]],
        refresh_dirs: list[str] | None = None,
        *,
        snapshots_by_hash: dict[str, dict[str, Any]] | None = None,
        allow_auto_organize: bool = True,
    ) -> None:
        if not entries:
            return
        for entry in entries:
            self._update_entry_state(entry, "rclone_refresh", "Actualisation rclone")
            entry["retry"] = {"full": False, "jellyfin": False}
        self._set_notification("Téléchargement terminé — actualisation des médias…", entry_id=entries[0]["id"])
        organize_results = await self._attempt_organize(
            entries, snapshots_by_hash, allow_auto_organize=allow_auto_organize
        )
        # An entry's rclone step is only skipped when its refresh was
        # actually confirmed inside the wrapper (postRefreshOk) — never
        # merely because the organization succeeded. Remaining entries get
        # targeted refreshes only:
        # - moved/confirmed entries: destination recursively + source
        #   parent non-recursively (the old source folder is gone; never
        #   recurse into it, even when the forced resume later failed);
        # - entries never moved: their still-existing source dirs;
        # - entries with no known dir: their parents, non-recursively.
        dest_retry_entries: list[dict[str, Any]] = []
        recursive_entries: list[dict[str, Any]] = []
        recursive_dirs: set[str] = set()
        parent_entries: list[dict[str, Any]] = []
        parent_dirs: set[str] = set()
        for entry in entries:
            result = organize_results.get(str(entry.get("id") or "")) or {}
            status = str(result.get("status") or "")
            moved_confirmed = result.get("moveConfirmed") is True
            if result.get("postRefreshOk") is True and (
                status in {"organized", "already_organized"} or moved_confirmed
            ):
                self._mark_step(
                    entry,
                    "rclone",
                    "success",
                    "Actualisation rclone effectuée (dossiers rafraîchis lors du rangement).",
                    attempts=1,
                )
                self._update_entry_state(entry, "mount_wait", "Attente du montage")
                continue
            if moved_confirmed or status in {"organized", "already_organized"}:
                # Destination refresh is retried below through the same
                # parent-first chain as the wrapper (ancestors non-recursive
                # and confirmed, then destination recursive), not through
                # the batch recursive call.
                if entry not in dest_retry_entries:
                    dest_retry_entries.append(entry)
                if entry not in parent_entries:
                    parent_entries.append(entry)
                for directory in result.get("sourceDirs") or []:
                    parent = str(directory).rsplit("/", 1)[0] if "/" in str(directory) else str(directory)
                    if parent:
                        parent_dirs.add(parent)
            else:
                contributed = False
                for directory in result.get("sourceDirs") or []:
                    if directory:
                        recursive_dirs.add(str(directory))
                        contributed = True
                if not contributed and refresh_dirs:
                    recursive_dirs.update(str(directory) for directory in refresh_dirs)
                    contributed = True
                if contributed:
                    if entry not in recursive_entries:
                        recursive_entries.append(entry)
                elif entry not in parent_entries:
                    parent_entries.append(entry)
                    parent_dirs.update(
                        self._parent_refresh_dirs([entry], snapshots_by_hash)
                    )
        # Per-torrent isolation: a failure closes only the affected entry;
        # the remaining entries continue through mount and Jellyfin.
        failed_entry_ids: set[str] = set()
        for entry in dest_retry_entries:
            dest_result = organize_results.get(str(entry.get("id") or "")) or {}
            dest_dirs = [
                str(directory)
                for directory in dest_result.get("destinationDirs") or []
                if directory
            ]
            if not dest_dirs:
                # No known destination: fall back to the generic targeted
                # recursive refresh for this entry.
                if entry not in recursive_entries:
                    recursive_entries.append(entry)
                recursive_dirs.update(str(directory) for directory in (refresh_dirs or []))
                continue
            dest_error: Exception | None = None
            for dest_dir in dest_dirs:
                dest_error = await _refresh_with_ancestors(
                    self.refresh_rclone,
                    dest_dir,
                    True,
                    str(entry.get("torrentHash") or ""),
                    "post-move-destination-retry",
                    progress_callback=self._processing.publish,
                    progress_stage="refreshing_destination",
                )
                if dest_error is not None:
                    break
            if dest_error is not None:
                detail = sanitize_error_message(
                    str(getattr(dest_error, "public_message", "") or dest_error)
                )
                self._mark_rclone_failed([entry], detail, _REFRESH_ATTEMPTS)
                failed_entry_ids.add(str(entry.get("id") or ""))
                continue
            self._mark_step(entry, "rclone", "success", "Actualisation rclone effectuée.", attempts=1)
            self._update_entry_state(entry, "mount_wait", "Attente du montage")
        live_recursive = [
            entry for entry in recursive_entries
            if str(entry.get("id") or "") not in failed_entry_ids
        ]
        if live_recursive:
            if recursive_dirs:
                if not await self._attempt_rclone(live_recursive, sorted(recursive_dirs)):
                    failed_entry_ids.update(
                        str(entry.get("id") or "") for entry in live_recursive
                    )
            else:
                # No targeted dir known for these entries: parents only.
                for pending_entry in live_recursive:
                    if pending_entry not in parent_entries:
                        parent_entries.append(pending_entry)
        live_parent = [
            entry for entry in parent_entries
            if str(entry.get("id") or "") not in failed_entry_ids
        ]
        if live_parent:
            if parent_dirs:
                if not await self._attempt_rclone(
                    live_parent, sorted(parent_dirs), recursive=False
                ):
                    failed_entry_ids.update(
                        str(entry.get("id") or "") for entry in live_parent
                    )
            elif not recursive_entries:
                # Last resort (no path information at all): legacy behavior.
                if not await self._attempt_rclone(live_parent, None):
                    failed_entry_ids.update(
                        str(entry.get("id") or "") for entry in live_parent
                    )
        survivors = [
            entry for entry in entries
            if str(entry.get("id") or "") not in failed_entry_ids
        ]
        if not survivors:
            self._close_processing_records(entries)
            return
        if not await self._attempt_mount(survivors):
            self._close_processing_records(entries)
            return
        if self._config.jellyfin_delay_seconds:
            await asyncio.sleep(self._config.jellyfin_delay_seconds)
        await self._attempt_jellyfin(survivors)
        self._close_processing_records(entries)

    def _mark_rclone_failed(
        self, entries: list[dict[str, Any]], last_error: str, attempts: int
    ) -> None:
        for entry in entries:
            self._mark_step(entry, "rclone", "failed", last_error, attempts=attempts)
            self._mark_step(entry, "mount", "skipped", "Montage non vérifié.")
            self._mark_step(entry, "jellyfin", "skipped", "Scan Jellyfin non lancé.")
            entry["errorMessage"] = last_error
            entry["retry"] = {"full": True, "jellyfin": False}
            self._update_entry_state(entry, "failed", "Échec définitif")
            self._publish_progress(
                str(entry.get("torrentHash") or ""),
                "failed",
                reason=last_error,
                code="rclone_refresh_failed",
                attempt=attempts,
            )
        if entries:
            self._set_notification(
                "Actualisation impossible — intervention requise",
                "critical",
                entry_id=entries[0]["id"],
            )

    async def _attempt_rclone(
        self,
        entries: list[dict[str, Any]],
        refresh_dirs: list[str] | None = None,
        *,
        recursive: bool = True,
        progress_stage: str = "refreshing_source",
    ) -> bool:
        last_error = "Actualisation rclone impossible."
        for attempt in range(1, self._config.max_rclone_retries + 1):
            for entry in entries:
                self._publish_progress(
                    str(entry.get("torrentHash") or ""),
                    progress_stage,
                    attempt=attempt,
                    max_attempts=self._config.max_rclone_retries,
                )
            try:
                await self.refresh_rclone(dirs=refresh_dirs, recursive=recursive)
                logger.info("Media automation: refresh rclone réussi (essai %d).", attempt)
                for entry in entries:
                    self._mark_step(entry, "rclone", "success", "Actualisation rclone effectuée.", attempts=attempt)
                    self._update_entry_state(entry, "mount_wait", "Attente du montage")
                return True
            except MediaAutomationError as exc:
                last_error = exc.public_message
                logger.warning("Media automation: refresh rclone refusé (essai %d): %s", attempt, last_error)
                await asyncio.sleep(min(20, attempt * 2))
        logger.warning("Media automation: refresh rclone échoué après %d essai(s).", self._config.max_rclone_retries)
        self._mark_rclone_failed(entries, last_error, self._config.max_rclone_retries)
        return False

    async def _attempt_mount(self, entries: list[dict[str, Any]]) -> bool:
        last_error = "Montage indisponible."
        for attempt in range(1, self._config.max_mount_retries + 1):
            try:
                await self.wait_for_mount()
                for entry in entries:
                    self._mark_step(entry, "mount", "success", "Montage disponible.", attempts=attempt)
                    self._update_entry_state(entry, "jellyfin_requested", "Scan Jellyfin demandé")
                self._set_notification("Montage disponible — scan Jellyfin lancé", entry_id=entries[0]["id"])
                return True
            except MediaAutomationError as exc:
                last_error = exc.public_message
                await asyncio.sleep(min(30, attempt * 3))
        for entry in entries:
            self._mark_step(entry, "mount", "failed", last_error, attempts=self._config.max_mount_retries)
            self._mark_step(entry, "jellyfin", "skipped", "Scan Jellyfin non lancé.")
            entry["errorMessage"] = last_error
            entry["retry"] = {"full": True, "jellyfin": False}
            self._update_entry_state(entry, "failed", "Échec définitif")
            self._publish_progress(
                str(entry.get("torrentHash") or ""),
                "failed",
                reason=last_error,
                code="mount_unavailable",
                attempt=self._config.max_mount_retries,
                max_attempts=self._config.max_mount_retries,
            )
        self._set_notification("Actualisation impossible — intervention requise", "critical", entry_id=entries[0]["id"])
        return False

    async def _attempt_jellyfin(self, entries: list[dict[str, Any]]) -> bool:
        last_error = "Scan Jellyfin impossible."
        for attempt in range(1, self._config.max_jellyfin_retries + 1):
            for entry in entries:
                self._publish_progress(
                    str(entry.get("torrentHash") or ""),
                    "jellyfin",
                    attempt=attempt,
                    max_attempts=self._config.max_jellyfin_retries,
                )
            try:
                targets = sorted({entry["jellyfin"]["library"] for entry in entries if entry["jellyfin"]["library"]})
                scan_result = await self.trigger_jellyfin_scan(targets)
                organize_failed = False
                for entry in entries:
                    library = entry["jellyfin"]["library"] or ("global" if scan_result["scope"] == "global" else "")
                    self._mark_step(
                        entry,
                        "jellyfin",
                        "success",
                        "Scan Jellyfin lancé.",
                        attempts=attempt,
                        library=library,
                        scope=scan_result["scope"],
                    )
                    entry["retry"] = {"full": False, "jellyfin": False}
                    organize_error = self._organize_failure(entry)
                    if organize_error:
                        # A Jellyfin success must never mask an organization
                        # failure: the entry stays in partial failure.
                        organize_failed = True
                        entry["errorMessage"] = organize_error
                        self._update_entry_state(entry, "partial_failure", "Échec partiel")
                        self._publish_progress(
                            str(entry.get("torrentHash") or ""),
                            "partial_failure",
                            reason=organize_error,
                            code="organize_failed",
                        )
                    else:
                        self._update_entry_state(entry, "completed", "Terminé")
                        organize_step = entry.get("organize") if isinstance(entry.get("organize"), dict) else {}
                        if organize_step.get("organizeStatus") == "skipped":
                            # A successful Jellyfin scan must not mask an
                            # ignored automatic organization: the processing
                            # record keeps the skipped status and its reason.
                            self._publish_progress(
                                str(entry.get("torrentHash") or ""),
                                "skipped",
                                reason=str(organize_step.get("result") or ""),
                                code=str(organize_step.get("code") or ""),
                                failed_stage=str(organize_step.get("failedStage"))
                                if organize_step.get("failedStage")
                                else None,
                            )
                        else:
                            self._publish_progress(
                                str(entry.get("torrentHash") or ""),
                                "completed",
                                reason="Traitement terminé — scan Jellyfin lancé.",
                            )
                if organize_failed:
                    self._set_notification(
                        "Scan Jellyfin lancé — rangement automatique en échec",
                        "warning",
                        entry_id=entries[0]["id"],
                    )
                else:
                    self._set_notification("Bibliothèque Jellyfin actualisée", entry_id=entries[0]["id"])
                return True
            except MediaAutomationError as exc:
                last_error = exc.public_message
                await asyncio.sleep(min(20, attempt * 2))
        for entry in entries:
            self._mark_step(entry, "jellyfin", "failed", last_error, attempts=self._config.max_jellyfin_retries, library=entry["jellyfin"]["library"])
            organize_error = self._organize_failure(entry)
            entry["errorMessage"] = (
                sanitize_error_message(f"{organize_error} ; {last_error}") if organize_error else last_error
            )
            entry["retry"] = {"full": False, "jellyfin": True}
            self._update_entry_state(entry, "partial_failure", "Échec partiel")
            organize_step = entry.get("organize") if isinstance(entry.get("organize"), dict) else {}
            skipped_reason = (
                str(organize_step.get("result") or "")
                if organize_step.get("organizeStatus") == "skipped"
                else ""
            )
            self._publish_progress(
                str(entry.get("torrentHash") or ""),
                "partial_failure",
                reason=(
                    sanitize_error_message(f"{skipped_reason} ; {entry['errorMessage']}")
                    if skipped_reason
                    else entry["errorMessage"]
                ),
                code="jellyfin_failed",
                attempt=self._config.max_jellyfin_retries,
                max_attempts=self._config.max_jellyfin_retries,
            )
        self._set_notification("Actualisation impossible — intervention requise", "warning", entry_id=entries[0]["id"])
        return False

    async def refresh_rclone(
        self,
        dirs: list[str] | None = None,
        *,
        recursive: bool = True,
        async_run: bool = False,
        timeout_seconds: float | None = None,
    ) -> None:
        key = (tuple(dirs or ()), bool(recursive), bool(async_run), timeout_seconds)
        inflight = self._rclone_inflight.get(key)
        if inflight is not None and inflight.done():
            # A finished refresh is never reused as proof of freshness: only
            # genuinely concurrent identical requests are coalesced.
            self._rclone_inflight.pop(key, None)
            inflight = None
        if inflight is not None:
            follower_started = time.monotonic()
            try:
                await asyncio.shield(inflight)
            except asyncio.CancelledError:
                if inflight.done() and self._rclone_inflight.get(key) is inflight:
                    self._rclone_inflight.pop(key, None)
                raise
            except Exception:
                # A follower of a failed leader still consumed a coalesced
                # logical call: count it (and its wait) before propagating.
                record_rclone_coalesced(time.monotonic() - follower_started)
                if inflight.done() and self._rclone_inflight.get(key) is inflight:
                    self._rclone_inflight.pop(key, None)
                raise
            record_rclone_coalesced(time.monotonic() - follower_started)
            if inflight.done() and self._rclone_inflight.get(key) is inflight:
                self._rclone_inflight.pop(key, None)
            return

        async def _leader_refresh() -> None:
            endpoint = (
                "rc"
                if self._config.rclone_refresh_mode in {"auto", "rc"}
                else "systemd"
            )
            leader_started = time.monotonic()
            try:
                await self._refresh_rclone_inner(
                    dirs=dirs,
                    recursive=recursive,
                    async_run=async_run,
                    timeout_seconds=timeout_seconds,
                )
            finally:
                record_rclone_request(endpoint, time.monotonic() - leader_started)

        task: asyncio.Task[None] = asyncio.ensure_future(_leader_refresh())
        self._rclone_inflight[key] = task
        try:
            await asyncio.shield(task)
        finally:
            if task.done() and self._rclone_inflight.get(key) is task:
                self._rclone_inflight.pop(key, None)

    def _get_rclone_client(self, timeout: float) -> httpx.AsyncClient:
        client = self._rclone_http_client
        if client is None or getattr(client, "is_closed", False):
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(timeout),
                trust_env=False,
                limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
            )
            self._rclone_http_client = client
        return client

    async def _refresh_rclone_inner(
        self,
        dirs: list[str] | None = None,
        *,
        recursive: bool = True,
        async_run: bool = False,
        timeout_seconds: float | None = None,
    ) -> None:
        mode = self._config.rclone_refresh_mode
        if mode not in {"auto", "rc", "systemd"}:
            raise MediaAutomationError("Mode de rafraîchissement rclone invalide.")
        if mode in {"auto", "rc"}:
            refresh_kwargs: dict[str, Any] = {"dirs": dirs, "recursive": recursive, "async_run": async_run}
            if timeout_seconds is not None:
                refresh_kwargs["timeout_seconds"] = timeout_seconds
            await self._refresh_rclone_rc(**refresh_kwargs)
            return
        if async_run:
            raise MediaAutomationError("Le mode systemd ne supporte pas le refresh asynchrone.")
        if timeout_seconds is None:
            await self._refresh_rclone_systemd()
        else:
            await self._refresh_rclone_systemd(timeout_seconds=timeout_seconds)
        return

    async def _refresh_rclone_rc(
        self,
        dirs: list[str] | None = None,
        *,
        recursive: bool = True,
        async_run: bool = False,
        timeout_seconds: float | None = None,
    ) -> None:
        if not self._config.rclone_rc_refresh_url:
            raise MediaAutomationError("Endpoint RC rclone non configuré.")
        params: dict[str, str] = {}
        refresh_dirs = [directory for directory in (dirs or []) if directory.strip()] or (
            [self._config.rclone_rc_refresh_dir] if self._config.rclone_rc_refresh_dir else []
        )
        for index, directory in enumerate(refresh_dirs[:8]):
            params["dir" if index == 0 else f"dir{index + 1}"] = directory
        if recursive:
            params["recursive"] = "true"
        if async_run:
            params["_async"] = "true"
        try:
            request_timeout = timeout_seconds or self._config.rclone_rc_timeout_seconds
            client = self._get_rclone_client(request_timeout)
            response = await client.post(
                self._config.rclone_rc_refresh_url,
                params=params,
                timeout=httpx.Timeout(request_timeout),
            )
        except httpx.HTTPError as exc:
            raise MediaAutomationError("Endpoint RC rclone inaccessible — montage non modifié.") from exc
        if response.status_code >= 400:
            raise MediaAutomationError(f"Rclone RC a refusé l'actualisation ({response.status_code}) — montage non modifié.")
        try:
            payload = response.json()
        except ValueError:
            if response.text.strip():
                raise MediaAutomationError("Réponse RC illisible — actualisation non confirmée.") from None
            payload = {}
        rc_error = _rc_refresh_error(payload)
        if rc_error:
            raise MediaAutomationError(
                f"Rclone RC a signalé une erreur: {sanitize_error_message(rc_error)} — actualisation non confirmée."
            )

    async def _refresh_rclone_systemd(self, *, timeout_seconds: float | None = None) -> None:
        raw_cmd = self._config.rclone_systemd_restart_cmd.strip()
        if not raw_cmd:
            raise MediaAutomationError("Commande systemd rclone non configurée.")
        command = [part for part in raw_cmd.split() if part]
        if command[:2] != ["systemctl", "restart"] or len(command) != 3:
            raise MediaAutomationError("Commande systemd rclone refusee.")
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds or 15)
        except TimeoutError as exc:
            process.kill()
            with contextlib.suppress(ProcessLookupError):
                await process.wait()
            raise MediaAutomationError("Commande systemd rclone expiree.") from exc
        if len(stdout) > 4096 or len(stderr) > 4096:
            raise MediaAutomationError("Sortie systemd rclone excessive.")
        if process.returncode != 0:
            raise MediaAutomationError("Commande systemd rclone refusee.")

    async def wait_for_mount(self) -> None:
        mount_path = Path(self._config.mount_path)
        if not mount_path.exists():
            raise MediaAutomationError("Le chemin du montage est introuvable.")
        try:
            if mount_path.is_dir():
                next(mount_path.iterdir(), None)
            else:
                mount_path.stat()
        except OSError as exc:
            raise MediaAutomationError("Le montage ne répond pas encore.") from exc

    async def _jellyfin_post(self, client: httpx.AsyncClient, path: str) -> httpx.Response:
        auth_attempts = [
            {"headers": {"X-Emby-Token": self._config.jellyfin_api_key}, "params": None},
            {"headers": None, "params": {"api_key": self._config.jellyfin_api_key}},
            {"headers": {"Authorization": f'MediaBrowser Token="{self._config.jellyfin_api_key}"'}, "params": None},
        ]
        last_response: httpx.Response | None = None
        for attempt in auth_attempts:
            response = await client.post(
                f"{self._config.jellyfin_api_url}{path}",
                headers=attempt["headers"],
                params=attempt["params"],
            )
            last_response = response
            if response.status_code != 401:
                return response
        return last_response if last_response is not None else httpx.Response(status_code=500)

    async def trigger_jellyfin_scan(self, library_ids: list[str]) -> dict[str, str]:
        if not self._config.jellyfin_api_key:
            raise MediaAutomationError("Clé API Jellyfin absente côté backend.")
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(MONITOR_HTTP_TIMEOUT_SECONDS),
                trust_env=False,
            ) as client:
                if library_ids:
                    for library_id in library_ids:
                        response = await self._jellyfin_post(client, f"/Items/{library_id}/Refresh")
                        if response.status_code >= 400:
                            if not self._config.jellyfin_global_fallback:
                                raise MediaAutomationError(f"Bibliothèque Jellyfin refusée ({response.status_code}).")
                            logger.warning(
                                "Jellyfin refused a targeted library refresh (status=%d); trying global refresh",
                                response.status_code,
                            )
                            fallback_response = await self._jellyfin_post(client, "/Library/Refresh")
                            if fallback_response.status_code >= 400:
                                raise MediaAutomationError(
                                    f"Bibliothèque Jellyfin refusée ({response.status_code}) et scan global refusé ({fallback_response.status_code})."
                                )
                            return {"scope": "global_fallback"}
                    return {"scope": "targeted"}
                if not self._config.jellyfin_global_fallback:
                    raise MediaAutomationError("Aucune bibliothèque Jellyfin mappée.")
                response = await self._jellyfin_post(client, "/Library/Refresh")
                if response.status_code >= 400:
                    raise MediaAutomationError(f"Jellyfin a refusé le scan ({response.status_code}).")
                return {"scope": "global"}
        except httpx.HTTPError as exc:
            raise MediaAutomationError("API Jellyfin indisponible.") from exc

    # -- Public projection for the Traitements page (Lots 1-3)------------
    # One sanitized shape shared by the initial HTTP load and the SSE
    # `processing` topic. Only render-useful fields are exposed: no absolute
    # save/target paths, no internal URLs, no secrets, no raw traces.

    def _validated_relative_destination(self, target_path: Any) -> str | None:
        raw = str(target_path or "").strip()
        if not raw:
            return None
        path = posixpath.normpath(raw.replace("\\", "/"))
        mount = posixpath.normpath(str(self._config.mount_path or "").replace("\\", "/"))
        root = posixpath.normpath(str(self._config.auto_organize_qbit_root or "").replace("\\", "/"))
        anchor = posixpath.basename(root) if root and root != "." else "qbittorrent"
        relative: str | None = None
        if mount and mount != "." and (path == mount or path.startswith(mount + "/")):
            relative = path[len(mount) :].lstrip("/") or anchor
        elif root and root != "." and (path == root or path.startswith(root + "/")):
            relative = path[len(root) :].lstrip("/")
            relative = posixpath.join(anchor, relative) if relative else anchor
        elif not posixpath.isabs(path) and (path == anchor or path.startswith(anchor + "/")):
            relative = path
        if not relative or relative == ".":
            return None
        segments = relative.split("/")
        if any(segment in {"", ".", ".."} for segment in segments):
            return None
        if len(relative) > 500:
            return None
        return relative

    @staticmethod
    def _project_step(step: Any) -> dict[str, Any] | None:
        if not isinstance(step, dict):
            return None
        projected: dict[str, Any] = {
            "status": str(step.get("status") or ""),
            "result": _short_text(step.get("result")),
        }
        attempts = _finite_number(step.get("attempts"))
        if attempts is not None:
            projected["attempts"] = int(attempts)
        if isinstance(step.get("scope"), str) and step["scope"]:
            projected["scope"] = str(step["scope"])[:40]
        if isinstance(step.get("organizeStatus"), str) and step["organizeStatus"]:
            projected["organizeStatus"] = str(step["organizeStatus"])[:40]
        return projected

    @staticmethod
    def _project_events(processing: dict[str, Any]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for event in processing.get("events") or []:
            if not isinstance(event, dict):
                continue
            stage = str(event.get("stage") or "")
            if stage not in STAGE_LABELS:
                continue
            projected: dict[str, Any] = {
                "stage": stage,
                "label": STAGE_LABELS[stage],
                "at": str(event.get("at") or ""),
                "activeStages": [
                    str(item) for item in (event.get("activeStages") or []) if str(item) in STAGE_LABELS
                ][:4],
            }
            attempt = _finite_number(event.get("attempt"))
            if attempt is not None:
                projected["attempt"] = int(attempt)
            max_attempts = _finite_number(event.get("maxAttempts"))
            if max_attempts is not None:
                projected["maxAttempts"] = int(max_attempts)
            if isinstance(event.get("kind"), str) and event["kind"]:
                projected["kind"] = str(event["kind"])[:20]
            # Segment bounds are only exposed when the registry actually
            # measured them; legacy events without them stay untouched
            # (no invented end times or durations).
            if isinstance(event.get("endedAt"), str) and event["endedAt"]:
                projected["endedAt"] = str(event["endedAt"])[:64]
            ended_duration = _finite_number(event.get("durationSeconds"))
            if ended_duration is not None:
                projected["durationSeconds"] = ended_duration
            events.append(projected)
        return events

    def _processing_item(
        self,
        entry: dict[str, Any] | None,
        processing: dict[str, Any] | None,
    ) -> dict[str, Any]:
        proc = processing if isinstance(processing, dict) else {}
        entry_state = str(entry.get("state") or "") if entry else ""
        organize_step = entry.get("organize") if entry and isinstance(entry.get("organize"), dict) else {}
        organize_status = str(organize_step.get("organizeStatus") or "")
        category = processing_category(
            entry_state=entry_state,
            processing=proc or None,
            organize_status=organize_status,
        )
        stage = str(proc.get("stage") or "")
        stage_label = str(proc.get("stageLabel") or STAGE_LABELS.get(stage, ""))
        if entry_state == "interrupted":
            status_label = "Interrompu"
        elif category == "active":
            status_label = stage_label or "En cours"
        elif category == "completed":
            status_label = "Terminé"
        elif category == "skipped":
            status_label = "Ignoré"
        else:
            status_label = str(entry.get("stateLabel") or "") if entry else ""
            status_label = status_label or stage_label or PROCESSING_CATEGORY_LABELS[category]
        stage_durations: dict[str, float] = {}
        raw_stage_durations = proc.get("stageDurations")
        for key, value in (raw_stage_durations.items() if isinstance(raw_stage_durations, dict) else []):
            number = _finite_number(value)
            if str(key) in STAGE_LABELS and number is not None:
                stage_durations[str(key)] = number
        total_seconds = _finite_number(proc.get("durationSeconds"))
        if total_seconds is None and proc:
            total_seconds = _finite_number(proc.get("workflowDurationSeconds"))
        organize_seconds = _finite_number(organize_step.get("organizationDurationSeconds"))
        if organize_seconds is None:
            organize_seconds = _finite_number(organize_step.get("totalDurationSeconds"))
        paused_complete = organize_step.get("pausedDurationComplete")
        reason = _short_text(proc.get("reason")) or _short_text(entry.get("errorMessage") if entry else "")
        entry_id = str(entry.get("id") or "") if entry else ""
        run_id = str(proc.get("runId") or "")
        name = str(
            (entry.get("torrentName") if entry else "") or proc.get("name") or "Torrent"
        ).strip()[:300]
        torrent_hash = str(
            (entry.get("torrentHash") if entry else "") or proc.get("hash") or ""
        ).strip().lower()
        item: dict[str, Any] = {
            "id": entry_id or (f"run:{run_id}" if run_id else f"live:{torrent_hash}"),
            "entryId": entry_id or None,
            "runId": run_id or None,
            "hash": torrent_hash or None,
            "name": name,
            "category": category,
            "statusLabel": status_label,
            "state": entry_state or None,
            "stage": stage or None,
            "stageLabel": stage_label or None,
            "activeStages": [
                str(item_) for item_ in (proc.get("activeStages") or []) if str(item_) in STAGE_LABELS
            ][:4],
            "failedStage": str(proc.get("failedStage")) if proc.get("failedStage") in PROCESSING_STAGES else None,
            "reason": reason,
            "attempt": int(proc["attempt"]) if isinstance(proc.get("attempt"), int) else None,
            "maxAttempts": int(proc["maxAttempts"]) if isinstance(proc.get("maxAttempts"), int) else None,
            "destinationLabel": _short_text(proc.get("destinationLabel"), limit=40) or None,
            "destinationPath": (
                self._validated_relative_destination(organize_step.get("targetPath"))
                if entry
                else None
            ),
            "startedAt": str(proc.get("startedAt") or (entry.get("completedAt") if entry else "") or ""),
            "finishedAt": str(proc.get("finishedAt") or ""),
            "updatedAt": str(
                proc.get("updatedAt") or (entry.get("updatedAt") if entry else "") or ""
            ),
            "completedAt": str(entry.get("completedAt") or "") if entry else "",
            "durationSeconds": total_seconds,
            "stageDurations": stage_durations,
            "stages": [
                str(s)
                for s in (proc.get("stages") if isinstance(proc.get("stages"), list) else [])
                if str(s) in STAGE_LABELS
            ],
            "events": self._project_events(proc),
            "eventsTruncated": bool(proc.get("eventsTruncated")),
            "durations": {
                "totalSeconds": total_seconds,
                "beforeSeedSeconds": _finite_number(organize_step.get("detectionToSeedSeconds")),
                "timeToSeedSeconds": _finite_number(organize_step.get("timeToSeedSeconds")),
                "pausedSeconds": _finite_number(organize_step.get("pausedDurationSeconds")),
                "pausedComplete": paused_complete if isinstance(paused_complete, bool) else None,
                "organizeSeconds": organize_seconds,
                "lockWaitSeconds": _finite_number(organize_step.get("lockWaitSeconds")),
            },
            "steps": (
                {
                    "organize": self._project_step(entry.get("organize")),
                    "rclone": self._project_step(entry.get("rclone")),
                    "mount": self._project_step(entry.get("mount")),
                    "jellyfin": self._project_step(entry.get("jellyfin")),
                }
                if entry
                else {"organize": None, "rclone": None, "mount": None, "jellyfin": None}
            ),
            "live": bool(entry is None or str(proc.get("status") or "") == "active"),
        }
        return item

    def _build_processing_items(self, *, include_terminal: bool) -> list[dict[str, Any]]:
        """Project retained entries (and optionally terminal history).

        The live SSE path passes include_terminal=False so terminal
        chronologies are never reprojected every second; only active
        retained/provisional rows are built there.
        """
        live_records = {
            torrent_hash: record
            for torrent_hash in self._processing.snapshot()["records"]
            if (record := self._processing.get(torrent_hash)) is not None
        }
        items: list[dict[str, Any]] = []
        consumed_runs: set[str] = set()
        consumed_entries: set[str] = set()
        active_entry_counts: dict[str, int] = {}
        for candidate_entry in self._history[: self._config.history_limit]:
            if str(candidate_entry.get("state") or "") in ACTIVE_ENTRY_STATES:
                key = str(candidate_entry.get("torrentHash") or "").lower()
                active_entry_counts[key] = active_entry_counts.get(key, 0) + 1
        for entry in self._history[: self._config.history_limit]:
            entry_id = str(entry.get("id") or "")
            entry_state = str(entry.get("state") or "")
            is_active_entry = entry_state in ACTIVE_ENTRY_STATES
            if entry_id:
                consumed_entries.add(entry_id)
            if not include_terminal and not is_active_entry:
                # Still consume a matching live run so it cannot reappear
                # as a provisional row below.
                torrent_hash = str(entry.get("torrentHash") or "").lower()
                candidate = live_records.get(torrent_hash)
                if candidate and str(candidate.get("entryId") or "") == entry_id:
                    if str(candidate.get("runId") or ""):
                        consumed_runs.add(str(candidate["runId"]))
                continue
            stored = entry.get("processing") if isinstance(entry.get("processing"), dict) else None
            live = None
            torrent_hash = str(entry.get("torrentHash") or "").lower()
            candidate = live_records.get(torrent_hash)
            if candidate:
                candidate_entry = str(candidate.get("entryId") or "")
                same_run = bool(
                    stored
                    and candidate.get("startedAt")
                    and str(candidate.get("startedAt")) == str(stored.get("startedAt") or "")
                )
                unbound_active_retry = (
                    not candidate_entry
                    and str(candidate.get("status") or "") == "active"
                    and entry_state in ACTIVE_ENTRY_STATES
                    and active_entry_counts.get(torrent_hash, 0) == 1
                )
                if (candidate_entry and candidate_entry == entry_id) or same_run or unbound_active_retry:
                    live = candidate
            if live is not None and str(live.get("runId") or ""):
                consumed_runs.add(str(live["runId"]))
            items.append(self._processing_item(entry, live or stored))
        for torrent_hash, record in live_records.items():
            run_id = str(record.get("runId") or "")
            if run_id and run_id in consumed_runs:
                continue
            record_entry = str(record.get("entryId") or "")
            if record_entry and record_entry in consumed_entries:
                continue
            # Live-only rows are provisional (published before an entry
            # exists) or active retries. Terminal records whose entry is
            # no longer retained were evicted from history; resurrecting
            # them here would break the configured retention limit.
            if str(record.get("status") or "") != "active":
                continue
            items.append(self._processing_item(None, record))
        return items

    def processing_view(self) -> dict[str, Any]:
        """Sanitized, merged view of history entries + live provisional runs.

        Reads only in-memory state: no qBittorrent/rclone/Jellyfin calls, so
        the SSE topic and this endpoint stay cheap with several tabs open.
        """
        return {
            "enabled": self._config.enabled,
            "items": self._build_processing_items(include_terminal=True),
            "historyLimit": self._config.history_limit,
            "revision": self._processing.revision,
            "historyRevision": self._history_revision(),
            "generatedAt": now_iso(),
        }

    def processing_live_view(self) -> dict[str, Any]:
        """SSE payload for the Traitements topic.

        Only active rows (retained active entries plus live provisional
        runs) are built and sent, with the terminal-only history revision
        so clients can refetch the full GET projection when terminal
        history changes. Terminal chronologies are not reprojected here.
        """
        return {
            "enabled": self._config.enabled,
            "activeItems": self._build_processing_items(include_terminal=False),
            "historyRevision": self._history_revision(),
            "generatedAt": now_iso(),
        }

    def processing_summary(self) -> dict[str, Any]:
        view = self.processing_view()
        items_all = view["items"]
        counts = {"active": 0, "completed": 0, "verify": 0, "skipped": 0}
        for item in items_all:
            category = str(item.get("category") or "")
            if category in counts:
                counts[category] += 1
        grouped: list[dict[str, Any]] = []
        for category in ("verify", "active", "completed", "skipped"):
            group = [item for item in items_all if item.get("category") == category]
            group.sort(key=lambda item: str(item.get("updatedAt") or item.get("startedAt") or ""), reverse=True)
            grouped.extend(group)
        top: list[dict[str, Any]] = []
        for item in grouped[:3]:
            entry_id = item.get("entryId")
            run_id = item.get("runId")
            selection = entry_id or run_id or item.get("id")
            url = f"{PROCESSING_PUBLIC_PREFIX or ''}/?id={selection}" if selection else f"{PROCESSING_PUBLIC_PREFIX or ''}/"
            top.append(
                {
                    "id": item.get("id"),
                    "entryId": entry_id,
                    "runId": run_id,
                    "hash": item.get("hash"),
                    "name": item.get("name"),
                    "category": item.get("category"),
                    "statusLabel": item.get("statusLabel"),
                    "stage": item.get("stage"),
                    "stageLabel": item.get("stageLabel"),
                    "reason": item.get("reason") or "",
                    "durationSeconds": item.get("durationSeconds"),
                    "startedAt": item.get("startedAt"),
                    "finishedAt": item.get("finishedAt"),
                    "updatedAt": item.get("updatedAt"),
                    "attempt": item.get("attempt"),
                    "maxAttempts": item.get("maxAttempts"),
                    "failedStage": item.get("failedStage"),
                    "url": url,
                }
            )
        return {
            "enabled": self._config.enabled,
            "activeCount": counts["active"],
            "completedCount": counts["completed"],
            "verifyCount": counts["verify"],
            "skippedCount": counts["skipped"],
            "totalCount": len(items_all),
            "historyRevision": view["historyRevision"],
            "generatedAt": view["generatedAt"],
            "items": top,
        }

    def automation_performance(self) -> dict[str, Any]:
        retention = int(getattr(self._automation_metrics, "retention_days", 90) or 90)
        empty = {"generatedAt": None, "timezone": "UTC", "retentionDays": retention, "coverage": {}, "windows": {}}
        try:
            result = self._automation_metrics.snapshot()
        except Exception:
            logger.warning("automation performance snapshot failed", exc_info=True)
            return empty
        return result if isinstance(result, dict) else empty

    def snapshot(self) -> dict[str, Any]:
        entries = [dict(item) for item in self._history[: min(len(self._history), self._config.history_limit)]]
        return {
            "enabled": self._config.enabled,
            "entries": entries,
            "notification": dict(self._latest_notification) if self._latest_notification else None,
            "processing": self.processing_snapshot(),
        }

    def dashboard_alerts(self) -> list[dict[str, Any]]:
        from .monitoring import build_alert
        
        alerts: list[dict[str, Any]] = []
        for entry in self._history[:5]:
            if entry["state"] in {"failed", "partial_failure", "interrupted"}:
                alerts.append(
                    build_alert(
                        "critical" if entry["state"] == "failed" else "warning",
                        "Automatisation médias",
                        f"{entry['torrentName']} : {entry['errorMessage'] or entry['stateLabel']}",
                        action={
                            "kind": "open",
                            "label": "Afficher",
                            "url": f"{PROCESSING_PUBLIC_PREFIX or ''}/?id={entry['id']}",
                        },
                        code=f"media_{entry['id']}",
                    )
                )
        return alerts

    async def retry(self, entry_id: str, scope: str) -> dict[str, Any]:
        async with self._lock:
            entry = next((item for item in self._history if item.get("id") == entry_id), None)
            if not entry:
                raise HTTPException(status_code=404, detail=error_detail("workflow_not_found", "Historique introuvable.", "Actualiser"))
            if scope not in {"full", "jellyfin"}:
                raise HTTPException(status_code=422, detail=error_detail("workflow_retry_invalid", "Relance invalide.", "Réessayer"))
            if scope == "jellyfin" and not entry.get("retry", {}).get("jellyfin"):
                raise HTTPException(status_code=409, detail=error_detail("workflow_retry_forbidden", "Scan Jellyfin non relançable seul.", "Réessayer"))
            if scope == "full" and not entry.get("retry", {}).get("full"):
                raise HTTPException(status_code=409, detail=error_detail("workflow_retry_forbidden", "Workflow complet non relançable.", "Réessayer"))
            self._bind_processing_entry(str(entry.get("torrentHash") or ""), str(entry.get("id") or ""))
            entry["errorMessage"] = ""
            self._touch_history_revision(entry)
            if scope == "full":
                entry["rclone"] = {"status": "pending", "result": "Nouvelle tentative demandée."}
                entry["mount"] = {"status": "pending", "result": "En attente"}
                entry["jellyfin"] = {"status": "pending", "result": "En attente", "library": entry.get("jellyfin", {}).get("library", "")}
                # The recorded organize outcome is preserved as-is: a manual
                # retry must never relaunch the automatic organization. The
                # hash was also already persisted in _processed_hashes when
                # the completion was first enqueued, so it cannot re-enter
                # the pending queue either.
                try:
                    await self._run_full_workflow([entry], allow_auto_organize=False)
                except BaseException as exc:
                    self._publish_progress(
                        str(entry.get("torrentHash") or ""),
                        "failed",
                        reason="Traitement interrompu." if isinstance(exc, asyncio.CancelledError) else sanitize_error_message(str(exc)),
                        code="interrupted" if isinstance(exc, asyncio.CancelledError) else "unexpected_error",
                    )
                    if str(entry.get("state") or "") in ACTIVE_ENTRY_STATES:
                        entry["errorMessage"] = (
                            "Traitement interrompu."
                            if isinstance(exc, asyncio.CancelledError)
                            else sanitize_error_message(str(exc))
                        )
                        self._update_entry_state(entry, "failed", "Échec définitif")
                    # Refresh copied measures + compact metric on the terminal
                    # record just published (never reopens it as completed).
                    self._close_processing_records([entry])
                    raise
            else:
                self._update_entry_state(entry, "jellyfin_requested", "Scan Jellyfin demandé")
                try:
                    await self._attempt_jellyfin([entry])
                except BaseException as exc:
                    self._publish_progress(
                        str(entry.get("torrentHash") or ""),
                        "failed",
                        reason="Traitement interrompu." if isinstance(exc, asyncio.CancelledError) else sanitize_error_message(str(exc)),
                        code="interrupted" if isinstance(exc, asyncio.CancelledError) else "unexpected_error",
                    )
                    if str(entry.get("state") or "") in ACTIVE_ENTRY_STATES:
                        entry["errorMessage"] = (
                            "Traitement interrompu."
                            if isinstance(exc, asyncio.CancelledError)
                            else sanitize_error_message(str(exc))
                        )
                        self._update_entry_state(entry, "failed", "Échec définitif")
                    self._close_processing_records([entry])
                    raise
                # The Jellyfin attempt publishes its own terminal stage but
                # does not close/copy measures or record the compact metric;
                # do it here so a Jellyfin-only retry cannot leave stale
                # durations behind (re-seeded under a new timestamp later).
                self._close_processing_records([entry])
            self._save_state()
            return dict(entry)

    async def manual_action(self, action: str) -> dict[str, str]:
        async with self._lock:
            if action == "rclone-refresh":
                await self.refresh_rclone(async_run=True)
                self._set_notification("Actualisation rclone lancée manuellement.")
                self._save_state()
                return {"status": "ok", "message": "Actualisation rclone lancée — montage non démonté."}
            if action == "jellyfin-refresh":
                await self.trigger_jellyfin_scan([])
                self._set_notification("Scan Jellyfin lancé manuellement.")
                self._save_state()
                return {"status": "ok", "message": "Scan Jellyfin lancé."}
            raise HTTPException(
                status_code=404,
                detail=error_detail("manual_action_not_found", "Action manuelle inconnue.", "Actualiser"),
            )
