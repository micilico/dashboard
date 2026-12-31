"""Persistent registry and live progress helpers for direct downloads.

The registry stores only public, non-secret metadata. Gofile credentials,
ephemeral CDN links, rclone remote paths and local scratch paths never enter a
record. Chunk checkpoints live on the remote and are rediscovered on resume.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config

logger = logging.getLogger("cloud_panel.services.downloads")

ACTIVE_STATUSES = frozenset({"queued", "running", "pausing", "cancelling"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "interrupted", "cancelled"})
RESUMABLE_STATUSES = frozenset({"paused", "failed", "interrupted"})

_ALLOWED_UPDATE_FIELDS = frozenset(
    {
        "label",
        "status",
        "phase",
        "progress",
        "total",
        "speed",
        "averageSpeed",
        "etaSeconds",
        "file",
        "fileIndex",
        "fileCount",
        "stagingPath",
        "resumable",
        "message",
        "error",
        "jobId",
        "outcome",
        "reason",
        "startedAt",
        "finishedAt",
        "speedHistory",
    }
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_INTERNAL_FIELDS = frozenset({"_url"})


def _public_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a copy safe for the browser (internal URL fields stripped)."""
    return {
        key: copy.deepcopy(value)
        for key, value in record.items()
        if not str(key).startswith("_")
    }


def _clamp_int(value: object, default: int | None = 0) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


class DownloadRegistry:
    """Thread-safe public download state with atomic JSON persistence."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_entries: int | None = None,
    ) -> None:
        self._path = Path(path if path is not None else config.DOWNLOADS_STATE_PATH)
        self._max_entries = max(
            1,
            int(max_entries if max_entries is not None else config.DOWNLOADS_MAX_ENTRIES),
        )
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._controls: dict[str, dict[str, bool]] = {}
        self._history_at: dict[str, float] = {}
        self._revision = 0
        self._last_persist = 0.0
        self._load()

    # ── persistence ──

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            rows = payload.get("downloads", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                return
            for row in rows[-self._max_entries :]:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                    continue
                download_id = row["id"]
                if not download_id or len(download_id) > 128:
                    continue
                record = self._normalize_loaded(row)
                self._records[download_id] = record
            self._reconcile_interrupted()
        except (OSError, ValueError, TypeError):
            logger.warning("Unable to load downloads state")

    def _normalize_loaded(self, row: dict[str, Any]) -> dict[str, Any]:
        provider = str(row.get("provider") or "gofile")
        if provider not in {"gofile", "http"}:
            provider = "gofile"
        record = {
            "id": str(row.get("id") or ""),
            "provider": provider,
            "contentId": str(row.get("contentId") or "")[:128],
            "label": str(row.get("label") or ("Lien direct" if provider == "http" else "Lien Gofile"))[:200],
            "hasPassword": bool(row.get("hasPassword")),
            "status": str(row.get("status") or "interrupted")[:20],
            "phase": str(row.get("phase") or "")[:20],
            "progress": _clamp_int(row.get("progress"), 0) or 0,
            "total": _clamp_int(row.get("total"), None),
            "speed": 0,
            "averageSpeed": 0,
            "etaSeconds": None,
            "file": str(row.get("file") or "")[:200],
            "fileIndex": _clamp_int(row.get("fileIndex"), 0) or 0,
            "fileCount": _clamp_int(row.get("fileCount"), 0) or 0,
            "stagingPath": str(row.get("stagingPath") or "")[:500],
            "resumable": bool(row.get("resumable")),
            "message": str(row.get("message") or "")[:500],
            "error": row.get("error") if isinstance(row.get("error"), dict) else None,
            "jobId": str(row.get("jobId") or "")[:128],
            "outcome": str(row.get("outcome") or "")[:40],
            "reason": str(row.get("reason") or "")[:40],
            "createdAt": str(row.get("createdAt") or utc_now()),
            "startedAt": row.get("startedAt") if isinstance(row.get("startedAt"), str) else None,
            "finishedAt": row.get("finishedAt") if isinstance(row.get("finishedAt"), str) else None,
            "updatedAt": str(row.get("updatedAt") or utc_now()),
            "speedHistory": [
                max(0, int(value))
                for value in (row.get("speedHistory") or [])
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            ][-60:],
        }
        if record["error"] is not None:
            record["error"] = {
                key: str(record["error"].get(key, ""))[:500]
                for key in ("code", "message", "recovery")
            }
        for key in _INTERNAL_FIELDS:
            value = row.get(key)
            if isinstance(value, str) and value:
                record[key] = value[:4096]
        return record

    def _reconcile_interrupted(self) -> None:
        changed = False
        now = utc_now()
        for record in self._records.values():
            if record["status"] in ACTIVE_STATUSES or record["status"] == "running":
                record["status"] = "interrupted"
                record["speed"] = 0
                record["averageSpeed"] = 0
                record["etaSeconds"] = None
                record["finishedAt"] = now
                record["updatedAt"] = now
                record["message"] = "Téléchargement interrompu."
                record["error"] = {
                    "code": "job_interrupted",
                    "message": "Le téléchargement a été interrompu par le redémarrage du service.",
                    "recovery": "Reprendre le téléchargement",
                }
                changed = True
        if changed:
            self._revision += 1
            self._save_now()

    def _save_now(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "downloads": [copy.deepcopy(record) for record in self._ordered_records()],
            }
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._path.with_name(
                    f".{self._path.name}.{os.getpid()}.tmp"
                )
                temporary.write_text(
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
                os.replace(temporary, self._path)
                self._last_persist = time.monotonic()
            except (OSError, TypeError, ValueError):
                logger.warning("Unable to persist download state")

    def _maybe_persist(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_persist >= 0.5:
            self._save_now()

    def flush(self) -> None:
        with self._lock:
            self._save_now()

    def _ordered_records(self) -> list[dict[str, Any]]:
        return list(self._records.values())

    def _trim_locked(self) -> None:
        if len(self._records) <= self._max_entries:
            return
        terminal = [
            record
            for record in self._records.values()
            if record["status"] in TERMINAL_STATUSES
        ]
        terminal.sort(key=lambda item: str(item.get("finishedAt") or item.get("createdAt") or ""))
        for record in terminal[: max(0, len(self._records) - self._max_entries)]:
            self._records.pop(record["id"], None)
            self._controls.pop(record["id"], None)
            self._history_at.pop(record["id"], None)

    # ── CRUD and lifecycle ──

    def create(
        self,
        *,
        content_id: str = "",
        has_password: bool,
        resumable: bool,
        label: str | None = None,
        provider: str = "gofile",
        internal: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        download_id = uuid.uuid4().hex
        clean_provider = provider if provider in {"gofile", "http"} else "gofile"
        fallback_label = "Lien direct" if clean_provider == "http" else "Lien Gofile"
        clean_label = str(label or fallback_label)[:200] or fallback_label
        record = {
            "id": download_id,
            "provider": clean_provider,
            "contentId": str(content_id)[:128],
            "label": clean_label,
            "hasPassword": bool(has_password),
            "status": "queued",
            "phase": "resolving",
            "progress": 0,
            "total": None,
            "speed": 0,
            "averageSpeed": 0,
            "etaSeconds": None,
            "file": "",
            "fileIndex": 0,
            "fileCount": 0,
            "stagingPath": "",
            "resumable": bool(resumable),
            "message": "En attente de téléchargement…",
            "error": None,
            "jobId": "",
            "outcome": "",
            "reason": "",
            "createdAt": now,
            "startedAt": None,
            "finishedAt": None,
            "updatedAt": now,
            "speedHistory": [],
        }
        if isinstance(internal, dict):
            for key, value in internal.items():
                if key in _INTERNAL_FIELDS and isinstance(value, str) and value:
                    record[key] = value[:4096]
        with self._lock:
            self._records[download_id] = record
            self._controls[download_id] = {"pause": False, "cancel": False}
            self._trim_locked()
            self._revision += 1
            self._save_now()
            return _public_record(record)

    def get(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            return _public_record(record) if record is not None else None

    def get_internal(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            return copy.deepcopy(record) if record is not None else None

    def update(
        self,
        download_id: str,
        *,
        persist: bool = True,
        **fields: Any,
    ) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return None
            changed = False
            for key, value in fields.items():
                if key not in _ALLOWED_UPDATE_FIELDS:
                    continue
                if key in {"progress", "total"}:
                    value = _clamp_int(value, None)
                elif key in {"speed", "averageSpeed", "etaSeconds"}:
                    value = _clamp_int(value, None)
                elif key in {"fileIndex", "fileCount"}:
                    value = _clamp_int(value, 0) or 0
                elif key == "error":
                    if isinstance(value, dict):
                        value = {
                            part: str(value.get(part, ""))[:500]
                            for part in ("code", "message", "recovery")
                        }
                    else:
                        value = None
                elif key == "speedHistory":
                    value = list(value or [])[-60:]
                elif key in {"status", "phase"}:
                    value = str(value or "")[:20]
                elif key in {"file", "label", "message", "stagingPath", "jobId", "outcome", "reason"}:
                    value = str(value or "")[:500 if key in {"message", "stagingPath"} else 200]
                if record.get(key) != value:
                    record[key] = value
                    changed = True
            if not changed:
                return _public_record(record)
            record["updatedAt"] = utc_now()
            self._revision += 1
            self._maybe_persist(force=persist)
            return _public_record(record)

    def update_progress(
        self,
        download_id: str,
        *,
        message: str | None = None,
        progress: int | None = None,
        total: int | None = None,
        data: dict[str, Any] | None = None,
        speed: int | None = None,
        average_speed: int | None = None,
        eta_seconds: int | None = None,
        persist: bool = False,
    ) -> dict[str, Any] | None:
        payload = data or {}
        fields: dict[str, Any] = {}
        if message is not None:
            fields["message"] = message
        if progress is not None:
            fields["progress"] = progress
        if total is not None:
            fields["total"] = total
        phase = payload.get("phase")
        if isinstance(phase, str) and phase:
            fields["phase"] = phase[:20]
        for source_key, target_key in (
            ("file", "file"),
            ("fileIndex", "fileIndex"),
            ("fileCount", "fileCount"),
            ("stagingPath", "stagingPath"),
        ):
            if source_key in payload and payload[source_key] is not None:
                fields[target_key] = payload[source_key]
        if speed is not None:
            fields["speed"] = max(0, int(speed))
            now = time.monotonic()
            with self._lock:
                record = self._records.get(download_id)
                if record is not None:
                    history = list(record.get("speedHistory") or [])
                    last = self._history_at.get(download_id, 0.0)
                    if now - last >= 0.5:
                        history.append(max(0, int(speed)))
                        fields["speedHistory"] = history[-60:]
                        self._history_at[download_id] = now
        if average_speed is not None:
            fields["averageSpeed"] = max(0, int(average_speed))
        if eta_seconds is not None or "speed" in fields:
            fields["etaSeconds"] = None if eta_seconds is None else max(0, int(eta_seconds))
        return self.update(download_id, persist=persist, **fields)

    def control_intent(self, download_id: str) -> str | None:
        with self._lock:
            controls = self._controls.get(download_id)
            if not controls:
                return None
            if controls.get("cancel"):
                return "cancel"
            if controls.get("pause"):
                return "pause"
            return None

    def request_pause(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return None
            self._controls.setdefault(download_id, {"pause": False, "cancel": False})["pause"] = True
            if record["status"] in ACTIVE_STATUSES:
                record["status"] = "pausing"
                record["message"] = "Mise en pause…"
                record["updatedAt"] = utc_now()
                self._revision += 1
                self._save_now()
            return _public_record(record)

    def request_cancel(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return None
            self._controls.setdefault(download_id, {"pause": False, "cancel": False})["cancel"] = True
            if record["status"] in ACTIVE_STATUSES:
                record["status"] = "cancelling"
                record["message"] = "Annulation…"
                record["updatedAt"] = utc_now()
                self._revision += 1
                self._save_now()
            return _public_record(record)

    def clear_controls(self, download_id: str) -> None:
        with self._lock:
            self._controls[download_id] = {"pause": False, "cancel": False}

    def mark_cancelled(self, download_id: str, message: str = "Téléchargement annulé.") -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(download_id)
            if record is None:
                return None
            record["status"] = "cancelled"
            record["phase"] = ""
            record["speed"] = 0
            record["averageSpeed"] = 0
            record["etaSeconds"] = None
            record["message"] = message
            record["finishedAt"] = utc_now()
            record["updatedAt"] = utc_now()
            record["error"] = None
            record["stagingPath"] = ""
            record["jobId"] = ""
            self._revision += 1
            self._save_now()
            return _public_record(record)

    def remove(self, download_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.pop(download_id, None)
            self._controls.pop(download_id, None)
            self._history_at.pop(download_id, None)
            if record is None:
                return None
            self._revision += 1
            self._save_now()
            return _public_record(record)

    # ── public views ──

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            records = [_public_record(record) for record in self._ordered_records()]
            revision = self._revision
        active_first = sorted(
            records,
            key=lambda item: (
                0 if item["status"] in ACTIVE_STATUSES else (1 if item["status"] == "paused" else 2),
                _sort_timestamp(item.get("createdAt")),
            ),
            reverse=False,
        )
        active = [item for item in active_first if item["status"] in ACTIVE_STATUSES]
        remaining_statuses = ACTIVE_STATUSES | {"paused"}
        remaining = sum(
            max(0, (item.get("total") or 0) - (item.get("progress") or 0))
            for item in active_first
            if item["status"] in remaining_statuses
        )
        return {
            "revision": revision,
            "generatedAt": utc_now(),
            "summary": {
                "activeCount": len(active),
                "pausedCount": sum(1 for item in records if item["status"] == "paused"),
                "failedCount": sum(1 for item in records if item["status"] == "failed"),
                "totalSpeed": sum(int(item.get("speed") or 0) for item in active),
                "remainingBytes": remaining,
            },
            "downloads": active_first,
        }

    def fingerprint(self) -> dict[str, Any]:
        with self._lock:
            return {
                "revision": self._revision,
                "statuses": [
                    (
                        record["id"],
                        record["status"],
                        record["phase"],
                        record["progress"],
                        record["speed"],
                        record.get("etaSeconds"),
                        record.get("message"),
                    )
                    for record in self._records.values()
                ],
            }


def _sort_timestamp(value: object) -> str:
    return str(value or "")


_registry_lock = threading.Lock()
_registry: DownloadRegistry | None = None
_registry_path: Path | None = None


def get_registry() -> DownloadRegistry:
    """Return the process registry, rebuilding if the configured path changed."""
    global _registry, _registry_path
    path = Path(config.DOWNLOADS_STATE_PATH)
    with _registry_lock:
        if _registry is None or _registry_path != path:
            _registry = DownloadRegistry(path)
            _registry_path = path
        return _registry


def reset_registry() -> None:
    """Drop the cached registry (used by tests when the state path changes)."""
    global _registry, _registry_path
    with _registry_lock:
        _registry = None
        _registry_path = None


class SpeedTracker:
    """Sliding-window throughput and ETA from monotonic byte samples."""

    def __init__(self, *, window_seconds: float = 5.0) -> None:
        self._window = max(0.5, float(window_seconds))
        self._samples: list[tuple[float, int]] = []
        self._origin_time: float | None = None
        self._origin_bytes = 0

    def reset(self, bytes_done: int, *, now: float | None = None) -> None:
        moment = time.monotonic() if now is None else now
        self._samples = [(moment, max(0, int(bytes_done)))]
        self._origin_time = moment
        self._origin_bytes = max(0, int(bytes_done))

    def update(
        self,
        bytes_done: int,
        *,
        total_bytes: int | None = None,
        now: float | None = None,
    ) -> tuple[int, int, int | None]:
        moment = time.monotonic() if now is None else now
        current = max(0, int(bytes_done))
        if self._origin_time is None:
            self._origin_time = moment
            self._origin_bytes = current
        if not self._samples:
            self._samples.append((moment, current))
        elif current < self._samples[-1][1]:
            self._samples = [(moment, current)]
        else:
            self._samples.append((moment, current))
        cutoff = moment - self._window
        while len(self._samples) > 2 and self._samples[1][0] <= cutoff:
            self._samples.pop(0)
        oldest_time, oldest_bytes = self._samples[0]
        elapsed = moment - oldest_time
        instant = 0
        if elapsed > 0.05 and current > oldest_bytes:
            instant = int((current - oldest_bytes) / elapsed)
        total_elapsed = moment - self._origin_time
        average = 0
        if total_elapsed > 0.05 and current > self._origin_bytes:
            average = int((current - self._origin_bytes) / total_elapsed)
        eta: int | None = None
        if total_bytes is not None and total_bytes > current:
            if instant > 0:
                eta = int((total_bytes - current) / instant)
        elif total_bytes is not None and total_bytes <= current:
            eta = 0
        return instant, average, eta
