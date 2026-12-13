"""Persistent compact automation metrics (Lots 4-5).

One compact record per terminal workflow entry, keyed by entry id and
retained for 90 days by default. This history is independent from the
60-entry Traitements history. It is seeded once from valid existing
terminal entries and contains no chronology or file paths.

Metric definitions:
- ``beforeSeedSeconds``: detection-to-seed time when available. It falls
  back to wrapper-start-to-seed (``timeToSeedSeconds``) for older entries.
- ``timeToSeedSeconds``: post-move refresh duration is *not* included;
  this is the wrapper-start-to-confirmed-seed duration recorded by the
  auto-organizer. Older entries without it stay absent.
- ``pausedSeconds``: confirmed-pause to confirmed-resume duration. It is
  excluded from aggregates when ``pausedDurationComplete`` is false.
- ``renameSeconds``: measured ``renaming`` stage duration when known,
  otherwise rename POST plus confirmation wait (sleep not counted twice).
- ``pauseSeconds``: pause POST plus pause confirmation wait.
- ``refreshSeconds`` (rclone): organize refresh duration when present,
  otherwise the sum of the measured rclone stage durations.
- ``attempts``: maximum recorded attempt count for one treatment. It is
  a per-treatment maximum across steps, not a sum across retries.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("torrent_panel.automation_metrics")

RETENTION_DAYS = 90
TERMINAL_STATES = frozenset({"completed", "failed", "partial_failure", "interrupted"})
METRIC_KEYS = (
    "beforeSeedSeconds",
    "timeToSeedSeconds",
    "pausedSeconds",
    "organizeSeconds",
    "refreshSeconds",
    "totalSeconds",
    "renameSeconds",
    "pauseSeconds",
)
STEP_DEFS = (
    ("beforeSeed", "Temps avant partage", "beforeSeedSeconds"),
    ("timeToSeed", "Temps avant partage confirmé", "timeToSeedSeconds"),
    ("paused", "Pause", "pausedSeconds"),
    ("pause", "Mise en pause", "pauseSeconds"),
    ("rename", "Renommage", "renameSeconds"),
    ("organize", "Rangement", "organizeSeconds"),
    ("rclone", "rclone", "refreshSeconds"),
    ("total", "Total", "totalSeconds"),
)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def _step_attempts(entry: dict[str, Any]) -> int | None:
    values: list[int] = []
    for step_name in ("rclone", "mount", "jellyfin", "organize"):
        step = entry.get(step_name)
        if isinstance(step, dict):
            attempts = _finite_number(step.get("attempts"))
            if attempts is not None:
                values.append(int(attempts))
    if not values:
        processing = entry.get("processing")
        if isinstance(processing, dict):
            attempts = _finite_number(processing.get("attempt"))
            if attempts is not None:
                values.append(int(attempts))
    return max(values) if values else None


def metric_from_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Project one terminal workflow entry to a compact metric record."""
    if not isinstance(entry, dict):
        return None
    state = str(entry.get("state") or "")
    entry_id = str(entry.get("id") or "")
    if state not in TERMINAL_STATES or not entry_id:
        return None
    processing = entry.get("processing") if isinstance(entry.get("processing"), dict) else {}
    organize = entry.get("organize") if isinstance(entry.get("organize"), dict) else {}
    stamp = _parse_timestamp(
        str(entry.get("updatedAt") or processing.get("finishedAt") or entry.get("completedAt") or "")
    )
    if stamp is None:
        return None

    total = _finite_number(processing.get("durationSeconds"))
    if total is None:
        total = _finite_number(organize.get("workflowDurationSeconds"))
    organize_seconds = _finite_number(organize.get("organizationDurationSeconds"))
    if organize_seconds is None:
        organize_seconds = _finite_number(organize.get("totalDurationSeconds"))
    time_to_seed = _finite_number(organize.get("timeToSeedSeconds"))
    detection_to_seed = _finite_number(organize.get("detectionToSeedSeconds"))
    paused = _finite_number(organize.get("pausedDurationSeconds"))
    paused_complete = organize.get("pausedDurationComplete")
    paused_complete = paused_complete if isinstance(paused_complete, bool) else None

    rename_metrics = organize.get("renameMetrics") if isinstance(organize.get("renameMetrics"), dict) else {}
    # Real renaming-stage duration first. The registry records a
    # cumulative "renaming" stage duration when the organizer published
    # that stage. Otherwise sum the non-overlapping rename components:
    # POST time plus the post-POST confirmation wait. waitSeconds already
    # includes its scheduled sleeps, so sleepSeconds is never added again.
    stage_durations = processing.get("stageDurations") if isinstance(processing.get("stageDurations"), dict) else {}
    rename_seconds = _finite_number(stage_durations.get("renaming"))
    if rename_seconds is None:
        post_seconds = _finite_number(rename_metrics.get("postSeconds"))
        wait_seconds = _finite_number(rename_metrics.get("waitSeconds"))
        rename_components = [value for value in (post_seconds, wait_seconds) if value is not None]
        rename_seconds = round(sum(rename_components), 3) if rename_components else None
    pause_seconds = _finite_number(rename_metrics.get("pausePostSeconds"))
    if pause_seconds is None:
        pause_seconds = _finite_number(rename_metrics.get("pauseWaitSeconds"))
    elif _finite_number(rename_metrics.get("pauseWaitSeconds")) is not None:
        pause_seconds = round(pause_seconds + float(rename_metrics["pauseWaitSeconds"]), 3)  # type: ignore[arg-type]

    refresh = _finite_number(organize.get("refreshDurationSeconds"))
    if refresh is None:
        candidates = [
            value
            for value in (_finite_number(stage_durations.get(name)) for name in ("refreshing_source", "refreshing_destination"))
            if value is not None
        ]
        if candidates:
            refresh = sum(candidates)

    return {
        "entryId": entry_id,
        "at": _iso(stamp),
        "state": state,
        "beforeSeedSeconds": detection_to_seed if detection_to_seed is not None else time_to_seed,
        "timeToSeedSeconds": time_to_seed,
        "pausedSeconds": paused,
        "pausedComplete": paused_complete,
        "organizeSeconds": organize_seconds,
        "refreshSeconds": refresh,
        "renameSeconds": rename_seconds,
        "pauseSeconds": pause_seconds,
        "totalSeconds": total,
        "attempts": _step_attempts(entry),
    }


def _metric_stats(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    return {
        "count": len(ordered),
        "medianSeconds": round(float(statistics.median(ordered)), 3),
        "p95Seconds": round(float(ordered[index]), 3),
        "maxSeconds": round(float(ordered[-1]), 3),
    }


class AutomationMetricsStore:
    """Thread-safe JSON store for compact terminal automation metrics."""

    def __init__(self, state_path: Path, *, retention_days: int = RETENTION_DAYS) -> None:
        self._path = Path(state_path)
        self._retention = max(1, int(retention_days))
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._started_at: str | None = None
        self._seeded = False
        self._dirty = False
        self._load()

    @property
    def seeded(self) -> bool:
        return self._seeded

    @property
    def retention_days(self) -> int:
        return self._retention

    def _load(self) -> None:
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        records = payload.get("records")
        if isinstance(records, list):
            for record in records:
                if isinstance(record, dict) and record.get("entryId"):
                    if _parse_timestamp(record.get("at")) is not None:
                        self._records[str(record["entryId"])] = record
        started = payload.get("startedAt")
        self._started_at = str(started) if isinstance(started, str) and started else None
        self._seeded = payload.get("seeded") is True
        self._prune_locked()

    def _prune_locked(self, reference: datetime | None = None) -> int:
        stamps = [
            stamp
            for stamp in (_parse_timestamp(record.get("at")) for record in self._records.values())
            if stamp is not None
        ]
        ref = reference or (max(stamps) if stamps else datetime.now(UTC))
        cutoff = ref - timedelta(days=self._retention)
        removed = 0
        for entry_id in list(self._records):
            stamp = _parse_timestamp(self._records[entry_id].get("at"))
            if stamp is None or stamp < cutoff:
                del self._records[entry_id]
                removed += 1
        return removed

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "startedAt": self._started_at,
                "seeded": self._seeded,
                "records": sorted(self._records.values(), key=lambda record: str(record.get("at") or "")),
            }
            temporary = self._path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            temporary.replace(self._path)
            self._dirty = False
        except OSError as exc:
            logger.warning("automation metrics persist failed: %s", type(exc).__name__)

    def flush(self) -> None:
        with self._lock:
            if self._dirty:
                self._save_locked()

    def observe_entries(self, entries: list[dict[str, Any]], *, seed: bool = False) -> int:
        changed = 0
        with self._lock:
            entries = entries or []
            if self._started_at is None and entries:
                self._started_at = _iso(datetime.now(UTC))
            for entry in entries:
                record = metric_from_entry(entry)
                if record is None:
                    continue
                if seed:
                    record["seeded"] = True
                if self._records.get(record["entryId"]) != record:
                    self._records[record["entryId"]] = record
                    self._dirty = True
                    changed += 1
            if seed and not self._seeded:
                self._seeded = True
                self._dirty = True
            self._prune_locked()
            if self._dirty:
                self._save_locked()
        return changed

    def record_entry(self, entry: dict[str, Any]) -> int:
        return self.observe_entries([entry])

    def _window(
        self,
        records: list[dict[str, Any]],
        key: str,
        since: datetime,
        until: datetime,
        bucket: timedelta,
    ) -> dict[str, Any]:
        selected: list[tuple[datetime, dict[str, Any]]] = []
        for record in records:
            stamp = _parse_timestamp(record.get("at"))
            if stamp is not None and since <= stamp <= until:
                selected.append((stamp, record))

        counts = {"successful": 0, "failed": 0, "partial": 0, "interrupted": 0, "skipped": 0}
        for _stamp, record in selected:
            state = str(record.get("state") or "")
            if state == "completed":
                counts["successful"] += 1
            elif state == "failed":
                counts["failed"] += 1
            elif state == "partial_failure":
                counts["partial"] += 1
            elif state == "interrupted":
                counts["interrupted"] += 1
            else:
                counts["skipped"] += 1

        # Skipped treatments are excluded from both numerator and denominator.
        denominator = counts["successful"] + counts["failed"] + counts["partial"] + counts["interrupted"]

        def values_for(metric_key: str) -> list[float]:
            values: list[float] = []
            for _stamp, record in selected:
                if metric_key == "pausedSeconds" and record.get("pausedComplete") is False:
                    continue
                value = _finite_number(record.get(metric_key))
                if value is not None:
                    values.append(value)
            return values

        metrics = {metric_key: _metric_stats(values_for(metric_key)) for metric_key in METRIC_KEYS}
        steps = []
        for step_key, label, metric_key in STEP_DEFS:
            stats = metrics[metric_key]
            steps.append(
                {
                    "key": step_key,
                    "label": label,
                    "metricKey": metric_key,
                    "count": stats["count"] if stats else 0,
                    "medianSeconds": stats["medianSeconds"] if stats else None,
                    "p95Seconds": stats["p95Seconds"] if stats else None,
                    "maxSeconds": stats["maxSeconds"] if stats else None,
                }
            )

        attempt_values = [
            int(record["attempts"])
            for _stamp, record in selected
            if isinstance(record.get("attempts"), (int, float)) and not isinstance(record.get("attempts"), bool)
        ]
        # Align series buckets to UTC boundaries so bucket timestamps are
        # stable between snapshots taken seconds apart; the stats SSE
        # fingerprint then stays quiet when nothing changed (selection
        # itself still starts exactly at ``since``).
        if bucket >= timedelta(days=1):
            cursor = since.replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            cursor = since.replace(minute=0, second=0, microsecond=0)
        series: list[dict[str, Any]] = []
        while cursor < until:
            nxt = min(cursor + bucket, until)
            bucket_records = [
                record
                for stamp, record in selected
                if cursor <= stamp < nxt or (nxt >= until and stamp == until)
            ]
            before_values = [
                value
                for value in (_finite_number(record.get("beforeSeedSeconds")) for record in bucket_records)
                if value is not None
            ]
            total_values = [
                value
                for value in (_finite_number(record.get("totalSeconds")) for record in bucket_records)
                if value is not None
            ]
            def count_state(state: str) -> int:
                return sum(1 for record in bucket_records if str(record.get("state") or "") == state)

            successful = count_state("completed")
            failed = count_state("failed")
            partial = count_state("partial_failure")
            interrupted = count_state("interrupted")
            series.append(
                {
                    "at": _iso(cursor),
                    "total": len(bucket_records),
                    "successful": successful,
                    "failed": failed,
                    "partial": partial,
                    "interrupted": interrupted,
                    "skipped": len(bucket_records) - successful - failed - partial - interrupted,
                    "beforeSeedSeconds": round(float(statistics.median(before_values)), 3) if before_values else None,
                    "totalSeconds": round(float(statistics.median(total_values)), 3) if total_values else None,
                }
            )
            cursor = nxt

        return {
            "key": key,
            "since": _iso(since),
            "until": _iso(until),
            "sampleCount": len(selected),
            "total": len(selected),
            **counts,
            "successRate": round(counts["successful"] / denominator, 6) if denominator else None,
            "attempts": {
                "count": len(attempt_values),
                "totalAttempts": sum(attempt_values),
                "averageAttempts": round(sum(attempt_values) / len(attempt_values), 3) if attempt_values else None,
                "maxAttempts": max(attempt_values) if attempt_values else None,
                "definition": "maximum recorded attempt count per treatment",
            },
            "metrics": metrics,
            "steps": steps,
            "series": series,
        }

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(UTC)
        with self._lock:
            if self._prune_locked(current):
                # Persist the expiry now: a read-side prune that only lives
                # in memory would let the file regrow the same dead records
                # on every restart.
                self._dirty = True
                self._save_locked()
            records = sorted(self._records.values(), key=lambda record: str(record.get("at") or ""))
        stamps = [
            stamp
            for stamp in (_parse_timestamp(record.get("at")) for record in records)
            if stamp is not None
        ]
        windows: dict[str, Any] = {}
        for key, days, bucket in (
            ("24h", 1, timedelta(hours=1)),
            ("7d", 7, timedelta(days=1)),
            ("30d", 30, timedelta(days=1)),
        ):
            windows[key] = self._window(records, key, current - timedelta(days=days), current, bucket)
        coverage = {
            "retentionDays": self._retention,
            "startedAt": self._started_at or (_iso(stamps[0]) if stamps else None),
            "firstObservedAt": _iso(stamps[0]) if stamps else None,
            "earliestAt": _iso(stamps[0]) if stamps else None,
            "latestAt": _iso(stamps[-1]) if stamps else None,
            "observedDays": len({stamp.date().isoformat() for stamp in stamps}),
            "totalRecords": len(records),
            "seededFromHistory": bool(self._seeded),
        }
        return {
            "generatedAt": _iso(current),
            "timezone": "UTC",
            "retentionDays": self._retention,
            "coverage": coverage,
            "windows": windows,
        }
