"""Live per-torrent processing progress for the media workflow.

The media automation manager (and, through it, the automatic organizer)
publishes the current stage of every torrent being processed: queued at
download completion, then each organization / refresh / Jellyfin step, with
retry attempts and a terminal stage guaranteed on every outcome. The
frontend renders these records under the torrent name and in the details
dialog; they are carried by the existing ``torrents`` SSE topic.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("torrent_panel.processing_progress")

STAGE_LABELS: dict[str, str] = {
    "queued": "En attente de traitement",
    "preparing": "Préparation du traitement",
    "waiting_lock": "En attente du rangement précédent",
    "refreshing_source": "Actualisation du stockage",
    "inventory": "Recherche des fichiers",
    "analyzing": "Identification du contenu",
    "pausing": "Mise en pause",
    "renaming": "Renommage des fichiers",
    "moving": "Déplacement",
    "verifying": "Vérification du déplacement",
    "rechecking": "Revérification des fichiers",
    "resuming": "Activation du partage forcé",
    "refreshing_destination": "Actualisation de la bibliothèque",
    "jellyfin": "Lancement du scan Jellyfin",
    "completed": "Rangement terminé",
    "skipped": "Rangement ignoré",
    "partial_failure": "Intervention nécessaire",
    "failed": "Échec du traitement",
}

# Chronological order of the non-terminal stages, as listed in the product
# specification. The frontend timeline relies on the visited ``stages`` set,
# not only on this order, because the post-move destination refresh happens
# inside the organizer before the forced resume.
PROCESSING_STAGES: tuple[str, ...] = (
    "queued",
    "preparing",
    "waiting_lock",
    "refreshing_source",
    "inventory",
    "analyzing",
    "pausing",
    "renaming",
    "moving",
    "verifying",
    "rechecking",
    "resuming",
    "refreshing_destination",
    "jellyfin",
)

TERMINAL_STAGES = frozenset({"completed", "skipped", "partial_failure", "failed"})
WAITING_STAGES = frozenset({"queued", "waiting_lock"})

# Per-record chronology bound (Lot 2): transitions beyond this drop the
# oldest events and flag the truncation instead of growing without limit.
PROCESSING_MAX_EVENTS = 50

_URL_RE = re.compile(r"https?://\S+")
_LONG_HEX_RE = re.compile(r"[A-Fa-f0-9]{32,}")


def _sanitize(text: str, limit: int = 240) -> str:
    cleaned = _URL_RE.sub("[url masquée]", str(text or ""))
    cleaned = _LONG_HEX_RE.sub("[identifiant masqué]", cleaned)
    return cleaned.strip()[:limit]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ProcessingProgressRegistry:
    """In-memory, hash-keyed registry of processing records.

    Records are created on first publication, reopened when a new
    non-terminal stage is published after a terminal one (the organizer is a
    sub-step of the wider media workflow), and always end in a terminal
    stage on success, skip or failure so no indicator can stay stuck.
    """

    def __init__(self, *, max_records: int = 50) -> None:
        self._max_records = max(10, int(max_records))
        self._records: dict[str, dict[str, Any]] = {}
        # Monotonic counter bumped on every accepted publish/bind so the
        # Traitements view can discard stale HTTP responses (Lot 1).
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    def publish(
        self,
        torrent_hash: str,
        stage: str,
        *,
        attempt: int | None = None,
        max_attempts: int | None = None,
        destination_label: str | None = None,
        reason: str | None = None,
        code: str | None = None,
        name: str | None = None,
        failed_stage: str | None = None,
        active_stages: Iterable[str] | None = None,
    ) -> dict[str, Any] | None:
        torrent_hash = str(torrent_hash or "").strip().lower()
        stage = str(stage or "").strip()
        if not torrent_hash or stage not in STAGE_LABELS:
            return None
        now_mono = time.monotonic()
        record = self._records.get(torrent_hash)
        if record is None:
            now_iso = _now_iso()
            record = {
                "hash": torrent_hash,
                # Provisional run identity (Lot 3): stable before the
                # history entry exists, then bound to its entryId without
                # changing runId, so a UI selection survives the binding.
                "runId": secrets.token_hex(8),
                "entryId": None,
                "name": "",
                "stage": "",
                "stageLabel": "",
                "status": "active",
                "startedAt": now_iso,
                "stageStartedAt": now_iso,
                "activeStages": [],
                "updatedAt": now_iso,
                "finishedAt": None,
                "durationSeconds": None,
                "attempt": None,
                "maxAttempts": None,
                "destinationLabel": "",
                "reason": "",
                "code": "",
                "failedStage": None,
                "stages": [],
                "stageDurations": {},
                "events": [],
                "eventsTruncated": False,
                "_startedMono": now_mono,
                "_stageStartedMono": now_mono,
                "_activeStageStartedMono": {},
            }
            self._records[torrent_hash] = record

        previous_stage = str(record.get("stage") or "")
        is_terminal = stage in TERMINAL_STAGES
        was_terminal = previous_stage in TERMINAL_STAGES
        previous_attempt = record.get("attempt")

        if was_terminal and stage == "queued":
            # A fresh detection after a terminal outcome is a new execution
            # of this hash (Lot 3): start a distinct run/chronology instead
            # of merging it into the finished one. Reopens by any other
            # stage (e.g. the organizer's terminal followed by the wider
            # workflow's Jellyfin step) stay within the same run.
            now_iso = _now_iso()
            record.update(
                {
                    "runId": secrets.token_hex(8),
                    "entryId": None,
                    "stage": "",
                    "status": "active",
                    "startedAt": now_iso,
                    "stageStartedAt": now_iso,
                    "activeStages": [],
                    "updatedAt": now_iso,
                    "finishedAt": None,
                    "durationSeconds": None,
                    "attempt": None,
                    "maxAttempts": None,
                    "destinationLabel": "",
                    "name": "",
                    "reason": "",
                    "code": "",
                    "failedStage": None,
                    "stages": [],
                    "stageDurations": {},
                    "events": [],
                    "eventsTruncated": False,
                    "_startedMono": now_mono,
                    "_stageStartedMono": now_mono,
                    "_activeStageStartedMono": {},
                }
            )
            previous_stage = ""
            was_terminal = False
            previous_attempt = None

        # Parallel-safe active-stage segments (display durations only;
        # operation durations are measured separately by callers). The
        # desired active set preserves parallelism when a branch emits its
        # own primary stage without an explicit active_stages list.
        previous_active = [str(item) for item in (record.get("activeStages") or [])]
        active_started: dict[str, float] = record.setdefault("_activeStageStartedMono", {})
        if not isinstance(active_started, dict):
            active_started = {}
            record["_activeStageStartedMono"] = active_started
        for active_stage in previous_active:
            if active_stage not in active_started:
                try:
                    seeded = float(record.get("_stageStartedMono") or now_mono)
                except (TypeError, ValueError):
                    seeded = now_mono
                active_started[active_stage] = seeded

        if is_terminal:
            desired_active: list[str] = []
        elif active_stages is not None:
            candidates = (
                [active_stages] if isinstance(active_stages, str) else active_stages
            )
            sanitized: list[str] = []
            for candidate in candidates:
                value = str(candidate or "").strip()
                if (
                    value
                    and value in STAGE_LABELS
                    and value not in TERMINAL_STAGES
                    and value not in sanitized
                ):
                    sanitized.append(value)
                if len(sanitized) >= 4:
                    break
            desired_active = sanitized
        elif previous_active and stage in previous_active:
            desired_active = list(previous_active)
        else:
            desired_active = [stage]

        # Close segments for stages leaving the active set (accumulating
        # into stageDurations exactly like the previous primary-only logic)
        # and open segments for newly active stages. Stages that stay
        # active keep their original segment start, so a same-stage
        # republish or a parallel branch publish never resets them;
        # terminal closes all.
        durations = record.setdefault("stageDurations", {})
        desired_set = set(desired_active)
        for leaving_stage in list(active_started):
            if leaving_stage not in desired_set:
                try:
                    started_mono = float(active_started.pop(leaving_stage))
                except (TypeError, ValueError):
                    started_mono = now_mono
                if leaving_stage in PROCESSING_STAGES:
                    durations[leaving_stage] = round(
                        float(durations.get(leaving_stage, 0.0) or 0.0)
                        + max(0.0, now_mono - started_mono),
                        3,
                    )
        for joining_stage in desired_active:
            if joining_stage not in active_started:
                active_started[joining_stage] = now_mono

        if stage != previous_stage:
            # Attempt counters belong to the stage that produced them: a new
            # stage must never inherit a stale "Essai 2/3" counter.
            if attempt is None:
                record["attempt"] = None
            if max_attempts is None:
                record["maxAttempts"] = None
            # Keep _stageStartedMono updated to the primary stage's segment
            # start for compat (now for a terminal or non-active primary).
            record["_stageStartedMono"] = (
                float(active_started[stage]) if stage in active_started else now_mono
            )
            record["stageStartedAt"] = _now_iso()
            if not is_terminal and stage not in record["stages"]:
                record["stages"].append(stage)
            logger.debug(
                "processing[%s]: %s -> %s",
                torrent_hash[:8],
                previous_stage or "-",
                stage,
            )
        elif stage in active_started:
            record["_stageStartedMono"] = float(active_started[stage])

        if was_terminal and not is_terminal:
            # A later workflow step (destination refresh, Jellyfin, manual
            # retry) reopens a record the organizer already closed.
            record["finishedAt"] = None
            record["durationSeconds"] = None
            record["failedStage"] = None
            record["code"] = ""

        if is_terminal and stage in {"failed", "partial_failure", "skipped"}:
            record["failedStage"] = (
                failed_stage
                or (previous_stage if previous_stage in PROCESSING_STAGES else None)
                or record.get("failedStage")
            )

        record["stage"] = stage
        record["stageLabel"] = STAGE_LABELS[stage]
        record["status"] = stage if is_terminal else "active"
        record["activeStages"] = list(desired_active)
        record["updatedAt"] = _now_iso()
        if is_terminal:
            if not record.get("finishedAt") or not was_terminal:
                record["finishedAt"] = record["updatedAt"]
            total = now_mono - float(record.get("_startedMono") or now_mono)
            record["durationSeconds"] = round(max(0.0, total), 3)
            durations = record.setdefault("stageDurations", {})
            if (
                previous_stage in PROCESSING_STAGES
                and durations.get(previous_stage) is None
            ):
                stage_elapsed = now_mono - float(
                    record.get("_stageStartedMono") or now_mono
                )
                durations[previous_stage] = round(max(0.0, stage_elapsed), 3)
        if attempt is not None:
            try:
                record["attempt"] = max(1, int(attempt))
            except (TypeError, ValueError):
                pass
        if max_attempts is not None:
            try:
                record["maxAttempts"] = max(1, int(max_attempts))
            except (TypeError, ValueError):
                pass
        if destination_label is not None:
            label = _sanitize(str(destination_label).split("/")[0], limit=40)
            if label:
                record["destinationLabel"] = label
        if reason is not None:
            record["reason"] = _sanitize(str(reason))
        if code is not None:
            record["code"] = _sanitize(str(code), limit=120)
        if name:
            record["name"] = _sanitize(str(name), limit=160)

        # Chronology (Lot 2): record every observable transition with UTC
        # timestamps. A transition is a primary-stage change, an attempt
        # change, or a change of the active-branch set even when the
        # primary stage stays the same (parallel branches joining/leaving).
        # Each event opens a segment; when the next transition arrives the
        # previous segment is closed with endedAt and a monotone-clock
        # durationSeconds. Segments still open have only "at" (no invented
        # end/duration), and legacy events without those fields stay as-is.
        attempt_changed = attempt is not None and record.get("attempt") != previous_attempt
        active_changed = list(record.get("activeStages") or []) != previous_active
        if stage != previous_stage or attempt_changed or active_changed:
            events = record.setdefault("events", [])
            # Close the previous open segment at this transition instant.
            # Only the last event can be open; earlier ones were closed when
            # their successor arrived. Legacy events lacking a monotone
            # start are left untouched rather than backfilled.
            if events:
                previous_event = events[-1]
                if isinstance(previous_event, dict) and "endedAt" not in previous_event:
                    seg_started = previous_event.get("_mono")
                    if isinstance(seg_started, (int, float)) and not isinstance(seg_started, bool):
                        previous_event["endedAt"] = str(record.get("updatedAt") or _now_iso())
                        previous_event["durationSeconds"] = round(max(0.0, now_mono - float(seg_started)), 3)
            event: dict[str, Any] = {
                "stage": stage,
                "at": str(record.get("updatedAt") or _now_iso()),
                "attempt": record.get("attempt"),
                "maxAttempts": record.get("maxAttempts"),
                "activeStages": list(record.get("activeStages") or []),
                "kind": (
                    "terminal"
                    if is_terminal
                    else ("attempt" if attempt_changed and stage == previous_stage and not active_changed else ("active_stages" if active_changed and stage == previous_stage else "stage"))
                ),
                "_mono": now_mono,
            }
            events.append(event)
            while len(events) > PROCESSING_MAX_EVENTS:
                events.pop(0)
                record["eventsTruncated"] = True

        self._revision += 1
        self._prune()
        return self._public(record)

    def bind_entry(self, torrent_hash: str, entry_id: str) -> dict[str, Any] | None:
        """Associate the current run of a hash with its history entry id.

        The registry may publish (``queued``) before the history entry is
        created; binding keeps the same ``runId`` so selections made on the
        provisional identity resolve to the persisted entry afterwards.
        """
        record = self._records.get(str(torrent_hash or "").strip().lower())
        entry_id = str(entry_id or "").strip()
        if record is None or not entry_id:
            return None
        if record.get("entryId") != entry_id:
            record["entryId"] = entry_id
            self._revision += 1
        return self._public(record)

    def fail(
        self,
        torrent_hash: str,
        reason: str,
        *,
        code: str = "",
        failed_stage: str | None = None,
    ) -> dict[str, Any] | None:
        return self.publish(
            torrent_hash, "failed", reason=reason, code=code, failed_stage=failed_stage
        )

    def interrupt_active(
        self, reason: str = "Traitement interrompu.", *, code: str = "interrupted"
    ) -> int:
        """Close every active record (service shutdown) so none stays stuck."""
        interrupted = 0
        for torrent_hash, record in list(self._records.items()):
            if record.get("stage") in PROCESSING_STAGES:
                self.publish(
                    torrent_hash,
                    "failed",
                    reason=reason,
                    code=code,
                    failed_stage=str(record.get("stage") or ""),
                )
                interrupted += 1
        return interrupted

    def started_monotonic(self, torrent_hash: str) -> float | None:
        """Return the record's monotonic start (for callers measuring
        detection-to-seed time); not exposed in the public payload."""
        record = self._records.get(str(torrent_hash or "").strip().lower())
        if record is None:
            return None
        value = record.get("_startedMono")
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def get(self, torrent_hash: str) -> dict[str, Any] | None:
        record = self._records.get(str(torrent_hash or "").strip().lower())
        return self._public(record) if record is not None else None

    def snapshot(self) -> dict[str, Any]:
        # The chronology events are only consumed via get()/the Traitements
        # projection; keep them out of the high-cadence Torrents/dashboard
        # payloads to bound their size.
        records = {
            torrent_hash: {k: v for k, v in self._public(record).items() if k != "events"}
            for torrent_hash, record in self._records.items()
        }
        active = 0
        waiting = 0
        for record in records.values():
            if record["status"] != "active":
                continue
            if record["stage"] in WAITING_STAGES:
                waiting += 1
            else:
                active += 1
        return {
            "records": records,
            "activeCount": active,
            "waitingCount": waiting,
            "totalActive": active + waiting,
            "revision": self._revision,
        }

    def _prune(self) -> None:
        while len(self._records) > self._max_records:
            oldest_terminal = None
            for torrent_hash, record in self._records.items():
                if record.get("stage") in TERMINAL_STAGES:
                    oldest_terminal = torrent_hash
                    break
            if oldest_terminal is None:
                return
            del self._records[oldest_terminal]

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        def copy_value(value: Any) -> Any:
            if isinstance(value, list):
                return [dict(item) if isinstance(item, dict) else item for item in value]
            if isinstance(value, dict):
                return dict(value)
            return value

        def clean_event(event: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in event.items() if not str(k).startswith("_")}

        return {
            key: (
                [clean_event(item) if isinstance(item, dict) else item for item in value]
                if key == "events" and isinstance(value, list)
                else copy_value(value)
            )
            for key, value in record.items()
            if not key.startswith("_")
        }
