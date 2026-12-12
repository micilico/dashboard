"""Automatic organization of torrents that have just finished downloading.

This wrapper is deliberately stricter than the manual « Ranger ce torrent »
workflow:

- it never runs a cleanup/trash operation (any collision needing one is a
  skip, never a deletion);
- it refuses to act when the rclone mount inventory is unavailable;
- it waits for qBittorrent to confirm the move (location, owned paths and,
  when requested, the end of the recheck) before resuming anything;
- it only forces sharing once ``forceStart`` is confirmed active. On any
  doubt the torrent is left (or put back) in pause for manual review.

The plain ``apply_organization_plan`` used here keeps its historical
contract: pause, rename through qBittorrent, set location, stay paused. The
forced resume lives only in this module so the manual path is unchanged.
Errors are isolated per torrent: this function returns a result dict and
never raises for an expected failure.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import posixpath
import re
import time
from typing import Any, Awaitable, Callable

import httpx

from ..config import RCLONE_RC_TIMEOUT_SECONDS
from ..qbittorrent import QbitError
from .organizer import (
    _CHECKING_STATES,
    _adaptive_poll_delay,
    _common_root,
    _is_complete,
    _normalized_paths,
    _normalize_qbit_root,
    _path_key,
    _relative_to_qbit_root,
    _torrent_manifest_items,
    _torrent_plan,
    _torrents_fresh,
    apply_organization_plan,
    build_library_inventory,
    build_organization_plan,
)
from .organizer import LibraryInventoryCache
from .request_stats import rclone_coalesced_count, request_stats_scope
from .targeted_inventory import (
    audit_physical_paths,
    build_targeted_inventory,
    list_directory_entries,
    resolve_anchor,
)

logger = logging.getLogger("torrent_panel.auto_organize")

_ACTIVE_SEED_STATES = {"uploading", "stalledUP", "forcedUP", "queuedUP", "checkingUP"}
_PAUSED_STATES = {"pausedUP", "pausedDL", "stoppedUP", "stoppedDL"}
_COMPLETE_PAUSED_STATES = {"pausedUP", "stoppedUP"}
_ABNORMAL_STATES = {"missingFiles", "error"}
_SETTLED_STATES = _COMPLETE_PAUSED_STATES | _ACTIVE_SEED_STATES

# The pre-plan source refresh must not be stricter than the media workflow's
# own rclone step: a recursive refresh of the qbittorrent root routinely
# takes longer than a few seconds on the FUSE mount, and a 10 s cap turned
# slow-but-successful refreshes into spurious auto-organize skips.
_REFRESH_TIMEOUT_SECONDS = max(20.0, float(RCLONE_RC_TIMEOUT_SECONDS))
_REFRESH_ATTEMPTS = 3


async def _emit_progress(
    progress_callback: Callable[..., Any] | None,
    torrent_hash: str,
    stage: str,
    **extra: Any,
) -> None:
    """Publish a processing stage; a broken callback never breaks organizing."""
    if progress_callback is None:
        return
    try:
        outcome = progress_callback(torrent_hash, stage, **extra)
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:
        logger.debug("auto-organize[%s]: progress callback failed", torrent_hash[:8])


def _progress_stage_for_phase(phase: str) -> str:
    if str(phase).startswith("post-move"):
        return "refreshing_destination"
    return "refreshing_source"


class _SetLocationProgressQbit:
    """Delegate to the real qBittorrent client, publishing ``moving`` first.

    ``apply_organization_plan`` only reports one combined phase before the
    renames and the location change, so there is no hook between them.
    Intercepting ``set_location_many`` lets the progress record say
    ``renaming`` while files are renamed and ``moving`` *before* the real
    ``setLocation`` call — without changing the organizer's contract for the
    manual path.
    """

    def __init__(self, real_qbit: Any, on_set_location: Callable[..., Awaitable[Any]]) -> None:
        self._real_qbit = real_qbit
        self._on_set_location = on_set_location

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real_qbit, name)

    async def set_location_many(self, hashes: Any, path: Any) -> Any:
        await self._on_set_location(hashes, path)
        return await self._real_qbit.set_location_many(hashes, path)


def _destination_label(target_path: str, qbit_root: str) -> str:
    root = _normalize_qbit_root(qbit_root)
    target = posixpath.normpath(str(target_path or "").replace("\\", "/"))
    relative = ""
    if root and (target == root or target.startswith(root + "/")):
        relative = target[len(root):].lstrip("/")
    elif target:
        relative = target.lstrip("/")
    return relative.split("/", 1)[0] if relative else ""


def _sanitize_reason(message: str) -> str:
    cleaned = re.sub(r"https?://\S+", "[url masquée]", str(message or ""))
    cleaned = re.sub(r"[A-Fa-f0-9]{32,}", "[identifiant masqué]", cleaned)
    return cleaned[:240] or "Erreur non détaillée."


def _result(
    status: str,
    reason: str,
    *,
    torrent_hash: str = "",
    name: str = "",
    code: str = "",
    source_dirs: list[str] | None = None,
    destination_dirs: list[str] | None = None,
    target_path: str = "",
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "reason": _sanitize_reason(reason),
        "hash": torrent_hash,
        "name": name,
        "sourceDirs": list(source_dirs or []),
        "destinationDirs": list(destination_dirs or []),
        "targetPath": target_path,
    }
    if code:
        payload["code"] = code
    payload.update(extra)
    return payload


_TIMING_METRIC_KEYS = (
    "inventoryScanSeconds",
    "scanSeconds",
    "inventorySemaphoreWaitSeconds",
    "scanSemaphoreWaitSeconds",
    "metadataPrewarmSeconds",
    "prewarmSeconds",
    "metadataCacheOutcome",
    "jellyfinMetadataSeconds",
    "tmdbMetadataSeconds",
    "metadataSemaphoreWaitSeconds",
    "planBuildSeconds",
    "destinationRevalidationSeconds",
    "destRefreshSeconds",
    "preparationInventoryScanSeconds",
    "preparationMetadataPrewarmSeconds",
    "preparationMetadataCacheOutcome",
    "preparationPlanBuildSeconds",
    "preparationInventorySemaphoreWaitSeconds",
    "preparationJellyfinMetadataSeconds",
    "preparationTmdbMetadataSeconds",
    "preparationMetadataSemaphoreWaitSeconds",
    "preparationDestinationRevalidationSeconds",
    "preparationRetryInventoryScanSeconds",
    "preparationRetryMetadataPrewarmSeconds",
    "preparationRetryMetadataCacheOutcome",
    "preparationRetryPlanBuildSeconds",
    "preparationRetryInventorySemaphoreWaitSeconds",
    "preparationRetryJellyfinMetadataSeconds",
    "preparationRetryTmdbMetadataSeconds",
    "preparationRetryMetadataSemaphoreWaitSeconds",
    "revalidationInventoryScanSeconds",
    "revalidationMetadataPrewarmSeconds",
    "revalidationMetadataCacheOutcome",
    "revalidationPlanBuildSeconds",
    "revalidationInventorySemaphoreWaitSeconds",
    "revalidationJellyfinMetadataSeconds",
    "revalidationTmdbMetadataSeconds",
    "revalidationMetadataSemaphoreWaitSeconds",
    "revalidationDestinationRevalidationSeconds",
    "auditSeconds",
    "lockedRevalidationSeconds",
)


def _attach_timing_aggregates(
    result: dict[str, Any],
    metrics: dict[str, Any] | None,
    physical_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy timing aggregates computed from ``metrics`` onto ``result``.

    Measurement only: safe on an empty/absent metrics dict. Bucket
    aggregates are sums of the physical rclone call durations
    (``rcSeconds``, excluding coalesced follower records whose duration
    is follower wait, not network time) for records in each bucket/phase:
    prep source
    ancestors/target (``source``/``source-retry`` phases, ``:parent`` /
    ``:child`` bucket suffixes), locked destination revalidation
    (``destination-revalidation`` bucket), and the post-move destination /
    source-cleanup refreshes (``post-move-*`` phases). Scalar scan /
    prewarm / plan metrics recorded by ``_build_targeted_plan`` are copied
    through unchanged.
    """
    if not isinstance(result, dict) or not isinstance(metrics, dict):
        return result
    records = metrics.get("rcloneCalls") or []
    if not isinstance(records, list):
        records = []

    def _number(value: Any) -> float:
        try:
            return float(value) if isinstance(value, (int, float)) else 0.0
        except (TypeError, ValueError):
            return 0.0

    source_parent = 0.0
    source_child = 0.0
    destination_before = 0.0
    destination_after = 0.0
    source_cleanup = 0.0
    total_rc = 0.0
    total_wait = 0.0
    coalesced_records = 0
    follower_wait_from_records = 0.0
    for record in records:
        if not isinstance(record, dict):
            continue
        rc_seconds = _number(record.get("rcSeconds"))
        total_wait += _number(record.get("semaphoreWaitSeconds"))
        if record.get("coalesced"):
            # Follower of a singleflight leader: its rcSeconds is wait
            # time, not a physical network call. Never count it physical.
            coalesced_records += 1
            follower_wait_from_records += rc_seconds
            continue
        total_rc += rc_seconds
        bucket = str(record.get("bucket") or record.get("phase") or "")
        phase = str(record.get("phase") or "")
        prefix = bucket.split(":", 1)[0]
        suffix = bucket.rsplit(":", 1)[-1] if ":" in bucket else ""
        if prefix in {"source", "source-retry"}:
            if suffix == "parent":
                source_parent += rc_seconds
            elif suffix == "child":
                source_child += rc_seconds
        if bucket == "destination-revalidation":
            destination_before += rc_seconds
        if phase == "post-move-destination":
            destination_after += rc_seconds
        if phase == "post-move-source":
            source_cleanup += rc_seconds
    # RequestStatsScope is the source of truth for physical calls when a
    # snapshot is available: each physical call is counted exactly once,
    # by the workflow whose leader executed it. Records are the fallback
    # when no scope snapshot exists (direct callers / fake refreshers).
    snapshot_rclone = physical_snapshot.get("rclone") if isinstance(physical_snapshot, dict) else None
    if isinstance(snapshot_rclone, dict) and snapshot_rclone:
        physical_calls = sum(
            int(entry.get("calls") or 0)
            for entry in snapshot_rclone.values()
            if isinstance(entry, dict)
        )
        physical_seconds = sum(
            _number(entry.get("durationSeconds"))
            for entry in snapshot_rclone.values()
            if isinstance(entry, dict)
        )
        coalesced_calls = int(physical_snapshot.get("rcloneCoalescedCalls") or 0)
        result["rcloneFollowerWaitSeconds"] = round(
            _number(physical_snapshot.get("rcloneFollowerWaitSeconds")), 3
        )
    else:
        physical_calls = len(records) - coalesced_records
        physical_seconds = total_rc
        coalesced_calls = coalesced_records
        result.setdefault(
            "rcloneFollowerWaitSeconds", round(follower_wait_from_records, 3)
        )
    result["rclonePhysicalCalls"] = physical_calls
    result["rclonePhysicalSeconds"] = round(physical_seconds, 3)
    result["rcloneLogicalCalls"] = physical_calls + coalesced_calls
    result["rcloneSemaphoreWaitSeconds"] = round(total_wait, 3)
    result["rcloneRetrySleepSeconds"] = round(_number(metrics.get("retrySleepSeconds")), 3)
    if records:
        result["sourceParentSeconds"] = round(source_parent, 3)
        result["sourceChildSeconds"] = round(source_child, 3)
        result["destinationBeforeSeconds"] = round(destination_before, 3)
        result["destinationAfterSeconds"] = round(destination_after, 3)
        result["sourceCleanupSeconds"] = round(source_cleanup, 3)
    for key in _TIMING_METRIC_KEYS:
        if key in metrics and metrics.get(key) is not None:
            result[key] = metrics[key]
    return result


def _state(torrent: dict[str, Any] | None) -> str:
    return str((torrent or {}).get("state") or "")


def _save_path(torrent: dict[str, Any] | None) -> str:
    return str(
        (torrent or {}).get("savePath") or (torrent or {}).get("save_path") or ""
    ).rstrip("/")


def _force_start_active(torrent: dict[str, Any] | None) -> bool:
    if not torrent:
        return False
    value = torrent.get("forceStart", torrent.get("force_start"))
    return value is True


def _find_torrent(
    torrents: list[dict[str, Any]], torrent_hash: str
) -> dict[str, Any] | None:
    for torrent in torrents:
        if str(torrent.get("hash") or "").lower() == torrent_hash:
            return torrent
    return None


async def _fetch_torrent(qbit: Any, torrent_hash: str) -> dict[str, Any] | None:
    # Critical reads only: always bypass the client TTL cache so pauses,
    # resumes, moves and rechecks performed moments ago are visible now.
    return _find_torrent(await _torrents_fresh(qbit), torrent_hash)


def _manual_stop(snapshot: dict[str, Any] | None, fresh: dict[str, Any] | None) -> bool:
    """True when a user pause intervened between completion detection and now.

    The snapshot is taken by the media automation when the completion is
    first observed (start of the debounce window). A torrent that was
    actively seeding then and is now paused/stopped was stopped by hand in
    between: automatic organization must not override that decision.
    """
    if not snapshot:
        return False
    return _state(snapshot) in _ACTIVE_SEED_STATES and _state(fresh) in _PAUSED_STATES


def _mount_relative_dir(path_value: str, qbit_root: str, mount_root: str) -> str:
    """Translate a seedbox save/target path to a mount-relative refresh dir."""
    root = _normalize_qbit_root(qbit_root)
    anchor = posixpath.basename(root) if root else "qbittorrent"
    path = posixpath.normpath(str(path_value or "").replace("\\", "/"))
    mount = (
        posixpath.normpath(str(mount_root or "").replace("\\", "/"))
        if mount_root
        else ""
    )
    if mount and (path == mount or path.startswith(mount + "/")):
        relative = path[len(mount) :].lstrip("/")
        return relative or anchor
    if root and (path == root or path.startswith(root + "/")):
        relative = path[len(root) :].lstrip("/")
        return posixpath.join(anchor, relative) if relative else anchor
    if path and not posixpath.isabs(path):
        if path == ".":
            return anchor
        if path == anchor or path.startswith(anchor + "/"):
            return path
        return posixpath.join(anchor, path)
    return anchor


def _refresh_error_kind(exc: BaseException) -> str:
    """Classify a failed rclone refresh: timeout, connection, http or other.

    The media automation wraps httpx failures in its own exception type, so
    walk the cause chain looking for the original httpx failure first.
    """
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, httpx.TimeoutException):
            return "timeout"
        if isinstance(current, httpx.HTTPError):
            return "connection_error"
        current = current.__cause__
    message = str(getattr(exc, "public_message", "") or exc).casefold()
    name = type(exc).__name__.casefold()
    if "timeout" in name or "timed out" in message or "timeout" in message:
        return "timeout"
    if "refusé" in message:
        return "http_error"
    if "inaccessible" in message:
        return "connection_error"
    return "error"


async def _source_refresh_target(
    qbit: Any,
    torrent: dict[str, Any],
    torrent_hash: str,
    qbit_root: str,
    mount_root: str,
    *,
    files_payload: Any | None = None,
) -> tuple[str, bool]:
    """Mount-relative (dir, recursive) to refresh before planning a torrent.

    qBittorrent's ``content_path`` points straight at the torrent root
    folder for multi-file torrents and at the file itself for single-file
    ones, so it cannot be trusted blindly as a directory. The files
    manifest decides instead:

    - single file: refresh its parent directory, non-recursively (a file
      directly at the save root therefore refreshes just that root);
    - multi-file with a common root folder: refresh that folder,
      recursively;
    - multi-file without a common root: refresh the save path recursively;
    - manifest unavailable/empty: fall back to the save path, recursively.
    """
    save_path = _save_path(torrent)
    fallback = (_mount_relative_dir(save_path, qbit_root, mount_root), True)
    if files_payload is None and not callable(getattr(qbit, "files", None)):
        return fallback
    try:
        payload = files_payload if files_payload is not None else await qbit.files(torrent_hash)
    except Exception:
        return fallback
    paths = sorted(_normalized_paths(payload))
    if not paths:
        return fallback
    if len(paths) == 1:
        parent = posixpath.dirname(paths[0])
        target = f"{save_path}/{parent}" if parent and save_path else save_path
        return _mount_relative_dir(target, qbit_root, mount_root), False
    common_root = _common_root(paths)
    if common_root and save_path:
        target = f"{save_path}/{common_root}"
        return _mount_relative_dir(target, qbit_root, mount_root), True
    return fallback


def _ancestor_dirs(target_dir: str) -> list[str]:
    """Mount-relative ancestors of a dir, from the root down to its parent.

    E.g. ``qbittorrent/Series/Show/Saison 1`` ->
    ``[qbittorrent, qbittorrent/Series, qbittorrent/Series/Show]``.
    The rclone VFS cache can hide a newly created folder behind a stale
    parent listing: refreshing the child alone then discovers nothing,
    while refreshing each ancestor non-recursively, root first, does.
    """
    parts = [part for part in str(target_dir or "").split("/") if part]
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


async def _refresh_one_dir(
    refresh_rclone: Callable[..., Awaitable[Any]],
    directory: str,
    recursive: bool,
    torrent_hash: str,
    phase: str,
    *,
    progress_callback: Callable[..., Any] | None = None,
    progress_stage: str | None = None,
    semaphore: asyncio.Semaphore | None = None,
    metrics: dict[str, Any] | None = None,
    bucket: str | None = None,
) -> Exception | None:
    """Refresh one dir with the bounded retry policy; log every attempt.

    Measurement only: the semaphore wait (before ``async with semaphore``
    to acquiring it, 0 when no semaphore is given) is timed separately
    from the rclone call duration itself. Every attempt is logged at
    DEBUG and, when ``metrics`` is given, appended to
    ``metrics["rcloneCalls"]``; scheduled retry sleeps accumulate into
    ``metrics["retrySleepSeconds"]``.
    """
    last_error: Exception | None = None
    stage = progress_stage or _progress_stage_for_phase(phase)
    effective_bucket = bucket if bucket is not None else phase
    for attempt in range(1, _REFRESH_ATTEMPTS + 1):
        await _emit_progress(
            progress_callback, torrent_hash, stage, attempt=attempt, max_attempts=_REFRESH_ATTEMPTS
        )
        started = time.monotonic()
        wait_seconds = 0.0
        rc_seconds = 0.0
        rc_started: float | None = None
        coalesced_before = rclone_coalesced_count()
        try:
            if semaphore is not None:
                async with semaphore:
                    wait_seconds = time.monotonic() - started
                    rc_started = time.monotonic()
                    await refresh_rclone(
                        dirs=[directory],
                        recursive=recursive,
                        async_run=False,
                        timeout_seconds=_REFRESH_TIMEOUT_SECONDS,
                    )
                    rc_seconds = time.monotonic() - rc_started
            else:
                rc_started = time.monotonic()
                await refresh_rclone(
                    dirs=[directory],
                    recursive=recursive,
                    async_run=False,
                    timeout_seconds=_REFRESH_TIMEOUT_SECONDS,
                )
                rc_seconds = time.monotonic() - rc_started
            logger.debug(
                "auto-organize[%s]: phase=%s bucket=%s dir=%s recursive=%s "
                "attempt=%d wait_ms=%.3f rc_ms=%.3f outcome=%s",
                torrent_hash[:8],
                phase,
                effective_bucket,
                directory,
                recursive,
                attempt,
                wait_seconds * 1000.0,
                rc_seconds * 1000.0,
                "ok",
            )
            if metrics is not None:
                metrics.setdefault("rcloneCalls", []).append(
                    {
                        "phase": phase,
                        "bucket": effective_bucket,
                        "dir": directory,
                        "recursive": recursive,
                        "attempt": attempt,
                        "semaphoreWaitSeconds": round(wait_seconds, 3),
                        "rcSeconds": round(rc_seconds, 3),
                        "coalesced": rclone_coalesced_count() > coalesced_before,
                        "outcome": "ok",
                    }
                )
            if attempt > 1:
                logger.info(
                    "auto-organize[%s]: %s refresh succeeded on attempt %d "
                    "kind=ok duration_seconds=%.3f dir=%s recursive=%s "
                    "wait_ms=%.3f rc_ms=%.3f",
                    torrent_hash[:8],
                    phase,
                    attempt,
                    time.monotonic() - started,
                    directory,
                    recursive,
                    wait_seconds * 1000.0,
                    rc_seconds * 1000.0,
                )
            return None
        except Exception as exc:
            last_error = exc
            if rc_started is not None:
                rc_seconds = time.monotonic() - rc_started
            elif semaphore is not None:
                wait_seconds = time.monotonic() - started
            logger.debug(
                "auto-organize[%s]: phase=%s bucket=%s dir=%s recursive=%s "
                "attempt=%d wait_ms=%.3f rc_ms=%.3f outcome=%s",
                torrent_hash[:8],
                phase,
                effective_bucket,
                directory,
                recursive,
                attempt,
                wait_seconds * 1000.0,
                rc_seconds * 1000.0,
                "error",
            )
            if metrics is not None:
                metrics.setdefault("rcloneCalls", []).append(
                    {
                        "phase": phase,
                        "bucket": effective_bucket,
                        "dir": directory,
                        "recursive": recursive,
                        "attempt": attempt,
                        "semaphoreWaitSeconds": round(wait_seconds, 3),
                        "rcSeconds": round(rc_seconds, 3),
                        "coalesced": rclone_coalesced_count() > coalesced_before,
                        "outcome": "error",
                    }
                )
            logger.warning(
                "auto-organize[%s]: %s refresh attempt %d/%d failed "
                "kind=%s duration_seconds=%.3f dir=%s recursive=%s error=%s "
                "wait_ms=%.3f rc_ms=%.3f",
                torrent_hash[:8],
                phase,
                attempt,
                _REFRESH_ATTEMPTS,
                _refresh_error_kind(exc),
                time.monotonic() - started,
                directory,
                recursive,
                _sanitize_reason(
                    exc.public_message if isinstance(exc, QbitError) else str(exc)
                ),
                wait_seconds * 1000.0,
                rc_seconds * 1000.0,
            )
            if attempt < _REFRESH_ATTEMPTS:
                sleep_seconds = 0.5 * attempt
                if metrics is not None:
                    metrics["retrySleepSeconds"] = round(
                        float(metrics.get("retrySleepSeconds") or 0.0) + sleep_seconds, 3
                    )
                await asyncio.sleep(sleep_seconds)
    return last_error


async def _refresh_with_ancestors(
    refresh_rclone: Callable[..., Awaitable[Any]],
    target_dir: str,
    target_recursive: bool,
    torrent_hash: str,
    phase: str,
    *,
    include_target: bool = True,
    progress_callback: Callable[..., Any] | None = None,
    progress_stage: str | None = None,
    semaphore: asyncio.Semaphore | None = None,
    metrics: dict[str, Any] | None = None,
    bucket: str | None = None,
) -> Exception | None:
    """Refresh ancestors root-first (confirmed each), then the target dir.

    Stops at the first dir that keeps failing after its retries: deeper
    refreshes are pointless (and misleading) until ancestors are confirmed
    fresh. Never falls back to a recursive refresh of the whole library.

    Measurement only: ancestor steps are bucketed ``"<phase>:parent"`` and
    the target step ``"<phase>:child"`` (``bucket``, when given, replaces
    the phase as the bucket prefix; with ``include_target=False`` every
    step is an ancestor step).
    """
    prefix = bucket if bucket is not None else phase
    steps = [(ancestor, False, f"{prefix}:parent") for ancestor in _ancestor_dirs(target_dir)]
    if include_target:
        steps.append((target_dir, target_recursive, f"{prefix}:child"))
    for directory, recursive, step_bucket in steps:
        error = await _refresh_one_dir(
            refresh_rclone,
            directory,
            recursive,
            torrent_hash,
            phase,
            progress_callback=progress_callback,
            progress_stage=progress_stage,
            semaphore=semaphore,
            metrics=metrics,
            bucket=step_bucket,
        )
        if error is not None:
            return error
    return None


async def _refresh_destination_progressive(
    refresh_rclone: Callable[..., Awaitable[Any]],
    parent_relative: str,
    torrent_hash: str,
    *,
    mount_root: str,
    qbit_root: str,
    semaphore: asyncio.Semaphore | None = None,
    confirmed_dirs: set[str] | None = None,
    metrics: dict[str, Any] | None = None,
) -> Exception | None:
    """Refresh a not-yet-existing destination chain top-down.

    Walks the anchor-relative destination parent one segment at a time:
    refresh the current parent (confirming each rclone call), then inspect
    its freshly refreshed listing. Descent stops with success when the
    next segment is absent from that listing — a folder still to be
    created is the normal case (new film, new series, new season). A
    rclone "directory not found" is never trusted blindly: absent dirs
    are simply never refreshed, and any refresh failure, inspection
    uncertainty, or non-directory component returns an error so the
    caller refuses the mutation.
    """
    resolved = await asyncio.to_thread(resolve_anchor, mount_root, qbit_root)
    if resolved is None:
        return RuntimeError("destination anchor unavailable")
    _mount, anchor, anchor_prefix = resolved
    confirmed = confirmed_dirs if confirmed_dirs is not None else set()

    def mount_dir_for(relative_actual: str) -> str:
        bits = [bit for bit in anchor_prefix.split("/") if bit]
        if relative_actual:
            bits.extend(part for part in relative_actual.split("/") if part)
        if not bits:
            bits = [posixpath.basename(_normalize_qbit_root(qbit_root)) or "qbittorrent"]
        return "/".join(bits)

    async def refresh_confirmed(relative_actual: str) -> Exception | None:
        directory = mount_dir_for(relative_actual)
        if directory in confirmed:
            return None
        error = await _refresh_one_dir(
            refresh_rclone,
            directory,
            False,
            torrent_hash,
            "destination-revalidation",
            semaphore=semaphore,
            metrics=metrics,
            bucket="destination-revalidation",
        )
        if error is None:
            confirmed.add(directory)
        return error

    segments = [part for part in str(parent_relative or "").split("/") if part]
    current_relative = ""
    for segment in segments:
        error = await refresh_confirmed(current_relative)
        if error is not None:
            return error
        entries, status = await asyncio.to_thread(
            list_directory_entries, anchor, current_relative
        )
        if status != "ok" or entries is None:
            logger.warning(
                "auto-organize[%s]: destination inspection uncertain "
                "status=%s dir=%s",
                torrent_hash[:8],
                status,
                mount_dir_for(current_relative),
            )
            return RuntimeError(f"destination inspection uncertain: {status}")
        match = next(
            (
                (name, is_dir)
                for name, is_dir in entries.items()
                if name.casefold() == segment.casefold()
            ),
            None,
        )
        if match is None:
            # Confirmed absent from a freshly refreshed parent listing:
            # deeper folders cannot exist under it yet. Normal case.
            return None
        actual_name, is_directory = match
        if not is_directory:
            logger.warning(
                "auto-organize[%s]: destination component is not a directory dir=%s",
                torrent_hash[:8],
                mount_dir_for(current_relative),
            )
            return RuntimeError("destination component is not a directory")
        current_relative = (
            f"{current_relative}/{actual_name}" if current_relative else actual_name
        )
    return await refresh_confirmed(current_relative)


def _poll_delay(
    attempt: int,
    poll_seconds: float,
    remaining: float,
    *,
    adaptive: bool = True,
    cap: float | None = None,
) -> float:
    """Sleep duration before the next poll, never past the deadline.

    Adaptive mode ramps 0.1s -> poll_seconds (the configured ceiling, so a
    wait is never slower than the fixed cadence it replaces) and detects
    fast completions early. Fixed mode keeps the historical cadence.
    """
    ceiling = poll_seconds if cap is None else min(poll_seconds, cap)
    delay = _adaptive_poll_delay(attempt, ceiling) if adaptive else ceiling
    return min(max(0.0, delay), max(0.0, remaining))


async def _wait_until_settled(
    qbit: Any,
    torrent_hash: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
    adaptive: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """Wait for any in-flight recheck to finish. Returns (torrent, reason)."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last: dict[str, Any] | None = None
    attempt = 0
    while True:
        last = await _fetch_torrent(qbit, torrent_hash)
        if last is None:
            return None, "not_found"
        if _state(last) not in _CHECKING_STATES:
            return last, ""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return last, "checking_timeout"
        await asyncio.sleep(_poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive))
        attempt += 1


async def _verify_moved(
    qbit: Any,
    torrent_hash: str,
    *,
    expected_save_path: str,
    expected_files: set[str],
    timeout_seconds: float,
    poll_seconds: float,
    require_recheck_cycle: bool = False,
    snapshot_torrent: dict[str, Any] | None = None,
    manual_stop_applies: bool = False,
    adaptive: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """Confirm qBittorrent actually moved the torrent before any resume.

    Checks the effective save path, owned file paths, completeness, the end
    of an optional recheck and the absence of an abnormal state. When
    ``require_recheck_cycle`` is set, a checking state must actually be
    observed before the settled state is accepted: a recheck request that
    qBittorrent has accepted but not started yet still looks « complete and
    paused », so merely seeing a settled torrent is not proof the cycle ran.
    While waiting for that cycle to start, polling is tightened so a short
    cycle is less likely to slip between two polls unobserved.
    """
    expected_keys = {_path_key(path) for path in expected_files}
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last: dict[str, Any] | None = None
    reason = "move_not_confirmed"
    saw_checking = False
    attempt = 0
    while True:
        try:
            last = await _fetch_torrent(qbit, torrent_hash)
        except Exception:
            reason = "verification_unavailable"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last, reason
            cap = 0.5 if require_recheck_cycle and not saw_checking else None
            await asyncio.sleep(
                _poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive, cap=cap)
            )
            attempt += 1
            continue
        if last is None:
            return None, "not_found"
        if manual_stop_applies and _manual_stop(snapshot_torrent, last):
            return last, "manual_stop"
        state = _state(last)
        if state in _ABNORMAL_STATES:
            return last, f"abnormal_state:{state}"
        if state in _CHECKING_STATES:
            saw_checking = True
            reason = "checking_timeout"
        elif require_recheck_cycle and not saw_checking:
            reason = "recheck_not_started"
        elif _save_path(last) != expected_save_path.rstrip("/"):
            reason = "save_path_mismatch"
        elif not _is_complete(last):
            reason = "incomplete_after_move"
        elif state not in _SETTLED_STATES:
            reason = f"unexpected_state:{state or 'unknown'}"
        else:
            try:
                payload = await qbit.files(torrent_hash)
            except Exception:
                reason = "files_unavailable"
            else:
                if {
                    _path_key(path) for path in _normalized_paths(payload)
                } == expected_keys:
                    return last, ""
                reason = "files_mismatch"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return last, reason
        # While the recheck cycle has not been observed yet, keep polling
        # tight (0.5s cap) so a short cycle cannot slip between two polls.
        cap = 0.5 if require_recheck_cycle and not saw_checking else None
        await asyncio.sleep(
            _poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive, cap=cap)
        )
        attempt += 1


async def _pause_and_verify(
    qbit: Any,
    torrent_hash: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
    adaptive: bool = True,
) -> bool:
    """Pause the torrent, then verify the paused state is really effective.

    A pause request whose response is lost may still have been applied by
    qBittorrent, so the effective state is polled rather than trusting the
    call outcome. Returns True only when a paused/stopped state is observed.
    """
    with contextlib.suppress(Exception):
        await qbit.pause_many([torrent_hash])
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    attempt = 0
    while True:
        try:
            torrent = await _fetch_torrent(qbit, torrent_hash)
        except Exception:
            torrent = None
        if torrent is not None and _state(torrent) in _PAUSED_STATES:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        await asyncio.sleep(_poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive))
        attempt += 1


async def _resume_and_confirm_forced(
    qbit: Any,
    torrent_hash: str,
    *,
    expected_save_path: str,
    timeout_seconds: float,
    poll_seconds: float,
    adaptive: bool = True,
) -> tuple[bool, str]:
    """Resume with forced sharing and confirm it really became active.

    On any doubt — including a network error whose server-side effect is
    unknown, e.g. a resume that succeeded but whose response was lost — the
    torrent is systematically paused again and that paused state verified
    before reporting. The returned reason ends with ``pause_verified`` or
    ``pause_unconfirmed`` so callers never claim a pause that was not seen.
    """
    reason = ""
    try:
        # qBittorrent starts the torrent itself when force start is enabled
        # (it transitions to forcedUP); a separate resume call is not needed
        # and would be redundant.
        await qbit.set_force_start_many([torrent_hash], True)
    except Exception as exc:
        detail = (
            exc.public_message
            if isinstance(exc, QbitError)
            else _sanitize_reason(str(exc))
        )
        reason = f"resume_failed:{detail}"
    else:
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        reason = "forced_sharing_not_confirmed"
        attempt = 0
        while True:
            try:
                torrent = await _fetch_torrent(qbit, torrent_hash)
            except Exception:
                reason = "forced_sharing_verification_unavailable"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(
                    _poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive)
                )
                attempt += 1
                continue
            if torrent is None:
                reason = "not_found"
                break
            state = _state(torrent)
            if state in _ABNORMAL_STATES:
                reason = f"abnormal_state:{state}"
                break
            if (
                state == "forcedUP"
                and _force_start_active(torrent)
                and _is_complete(torrent)
                and _save_path(torrent) == expected_save_path.rstrip("/")
            ):
                return True, ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(_poll_delay(attempt, poll_seconds, remaining, adaptive=adaptive))
            attempt += 1
    paused = await _pause_and_verify(
        qbit,
        torrent_hash,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        adaptive=adaptive,
    )
    return False, f"{reason};{'pause_verified' if paused else 'pause_unconfirmed'}"


def _skip_reason_code(warning: dict[str, Any]) -> tuple[str, str]:
    reason = str(warning.get("reason") or "")
    lowered = reason.casefold()
    if "corbeille" in lowered or "métadonnées" in lowered:
        return "cleanup_required", reason
    if "collision" in lowered:
        return "collision", reason
    if "ambigu" in lowered:
        return "ambiguous_metadata", reason
    if "introuvable" in lowered:
        return "missing_files", reason
    if "archive" in lowered or "exécutable" in lowered:
        return "dangerous_content", reason
    if "incomplet" in lowered:
        return "incomplete", reason
    return "unclassified", reason or "Film, série, jeu ou livre non identifié"


async def _load_manifest(qbit: Any, torrent_hash: str) -> list[dict[str, Any]] | None:
    """Fetch one torrent manifest, or None when unavailable (never raises)."""
    if not callable(getattr(qbit, "files", None)):
        return None
    try:
        payload = await qbit.files(torrent_hash)
    except Exception:
        return None
    return payload if isinstance(payload, list) else None


async def _load_manifest_with_retry(
    qbit: Any,
    torrent_hash: str,
    *,
    attempts: int = 2,
    delay_seconds: float = 0.25,
) -> list[dict[str, Any]] | None:
    """Bounded manifest fetch for definitive (locked) revalidation.

    A stale manifest from preparation must never be substituted when the
    fresh read fails: callers abort without mutation instead.
    """
    for attempt in range(max(1, attempts)):
        payload = await _load_manifest(qbit, torrent_hash)
        if payload is not None:
            return payload
        if attempt + 1 < attempts:
            await asyncio.sleep(max(0.0, delay_seconds))
    return None


def _manifest_fingerprint(manifest: Any) -> tuple[tuple[str, int, int], ...]:
    """Stable (name, size, priority) fingerprint of a files payload."""
    items: list[tuple[str, int, int]] = []
    for item in manifest if isinstance(manifest, list) else []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        try:
            priority = int(item.get("priority") or 0)
        except (TypeError, ValueError):
            priority = 0
        items.append((str(item["name"]), size, priority))
    return tuple(sorted(items))


def _targeted_coverage_error(inventory: Any, required_dirs: set[str]) -> str | None:
    """Why a targeted inventory cannot prove presence/absence, or None.

    Verified coverage requires every required directory to be cleanly
    inspected or reliably absent, no uncertainty on any required dir, and
    no truncation. Anything else must never be read as "no collision".
    """
    if inventory is None or not getattr(inventory, "available", False):
        return "inventory_unavailable"
    if getattr(inventory, "truncated", False):
        return "inventory_truncated"
    uncertain = set(getattr(inventory, "uncertain_dirs", ()) or ())
    if uncertain & set(required_dirs):
        return "inventory_uncertain"
    inspected = set(getattr(inventory, "inspected_dirs", ()) or ())
    absent = set(getattr(inventory, "absent_dirs", ()) or ())
    if set(required_dirs) - inspected - absent:
        return "inventory_incomplete"
    return None


def _audit_entry_paths(
    entry: dict[str, Any],
    torrent: dict[str, Any],
    manifest: list[dict[str, Any]],
    mount_root: str,
    qbit_root: str,
) -> str | None:
    """Definitive per-path audit (sync; run via ``asyncio.to_thread``).

    Returns an error code or None. Source manifest paths and destination
    target paths are ``lstat``-ed under the anchor: any uncertain result
    blocks mutation, and an existing destination file outside the
    torrent's own manifest is a collision — regardless of what any
    inventory listing claimed.
    """
    resolved = resolve_anchor(mount_root, qbit_root)
    if resolved is None:
        return "inventory_unavailable"
    _mount, anchor, _prefix = resolved
    own_keys: set[str] = set()
    source_paths: list[str] = []
    for _item, physical in _torrent_manifest_items(torrent, manifest, qbit_root):
        if physical is None:
            return "inventory_unresolved"
        source_paths.append(physical)
        own_keys.add(_path_key(physical))
    target_path = str(entry.get("targetPath") or "")
    destination_paths: list[str] = []
    for target_file in entry.get("targetFiles") or []:
        physical = _relative_to_qbit_root(target_path, str(target_file), qbit_root)
        if physical is None:
            return "inventory_unresolved"
        destination_paths.append(physical)
    results = audit_physical_paths(anchor, [*source_paths, *destination_paths])
    if any(state is None for state in results.values()):
        return "inventory_uncertain"
    for physical in destination_paths:
        if results.get(_path_key(physical)) and _path_key(physical) not in own_keys:
            return "collision"
    return None


def _targeted_scopes(
    torrent: dict[str, Any],
    manifest: list[dict[str, Any]],
    qbit_root: str,
) -> tuple[set[str], bool]:
    """Anchor-relative parent dirs to inspect for one torrent.

    Returns (dirs, resolvable): dirs covers every manifest file's parent
    (source) — destination parents are added by the caller from the
    preliminary plan. ``resolvable`` is False when any manifest path cannot
    be resolved inside the qBittorrent root; the caller then falls back to
    the global inventory instead of guessing.
    """
    dirs: set[str] = set()
    items = _torrent_manifest_items(torrent, manifest, qbit_root)
    if not items:
        return dirs, False
    for _item, physical in items:
        if physical is None:
            return dirs, False
        dirs.add(posixpath.dirname(physical))
    return dirs, True


def _precise_destination_dir(entry: dict[str, Any], qbit_root: str, mount_root: str) -> str:
    """Mount-relative refresh dir covering only this torrent's new files.

    ``targetPath`` is the whole category (e.g. ``.../Series``); recursively
    refreshing it re-scans every other series. The final files live under
    ``<Category>/<Label>/[Saison N]/`` — refresh their common parent (inside
    the parent-first ancestor chain) instead.
    """
    target_path = str(entry.get("targetPath") or "")
    fallback = _mount_relative_dir(target_path, qbit_root, mount_root)
    parents: list[str] = []
    for target_file in entry.get("targetFiles") or []:
        physical = _relative_to_qbit_root(target_path, str(target_file), qbit_root)
        if physical:
            parents.append(posixpath.dirname(physical))
    parents = [parent for parent in parents if parent]
    if not parents:
        return fallback
    split_parents = [parent.split("/") for parent in parents]
    common: list[str] = []
    for components in zip(*split_parents):
        if len(set(components)) == 1:
            common.append(components[0])
        else:
            break
    if not common:
        return fallback
    anchor = _mount_relative_dir(qbit_root, qbit_root, mount_root)
    common_dir = "/".join(common)
    return f"{anchor}/{common_dir}" if anchor and common_dir != anchor else (anchor or fallback)


def _select_entry(
    plan: dict[str, Any], torrent_hash: str
) -> tuple[dict[str, Any] | None, bool, tuple[str, str] | None]:
    """Pick the plan outcome for one torrent: (entry, moved, skip).

    ``skip`` carries (code, reason) for the hard no-deletion cleanup rule
    and for warning-driven skips (missing files, collisions, ambiguity…).
    """
    warnings_for_hash = [
        warning
        for warning in plan.get("warnings", [])
        if str(warning.get("hash") or "").lower() == torrent_hash
    ]
    entries = [
        entry
        for entry in plan.get("entries", [])
        if str(entry.get("hash") or "").lower() == torrent_hash
    ]
    already = [
        entry
        for entry in plan.get("alreadyOrganized", [])
        if str(entry.get("hash") or "").lower() == torrent_hash
    ]
    # Hard rule for the automatic path: never delete/trash anything. A plan
    # entry that needs a cleanup (sidecar collision) is a skip, and the
    # cleanup operations are stripped before anything is applied.
    if any(entry.get("cleanup") for entry in entries) or any(
        "corbeille" in str(warning.get("reason") or "").casefold()
        for warning in warnings_for_hash
    ):
        return None, False, (
            "cleanup_required",
            "Collision nécessitant un nettoyage — rangement automatique ignoré, aucune suppression effectuée.",
        )
    if already and not entries:
        entry = dict(already[0])
        entry.pop("cleanup", None)
        return entry, False, None
    if entries:
        entry = dict(entries[0])
        entry.pop("cleanup", None)
        return entry, True, None
    code, reason = (
        _skip_reason_code(warnings_for_hash[0])
        if warnings_for_hash
        else ("unclassified", "Film, série, jeu ou livre non identifié")
    )
    return None, False, (code, reason)


async def _load_global_inventory(
    mount_root: str,
    qbit_root: str,
    inventory_cache: Any | None,
    inventory_semaphore: asyncio.Semaphore | None = None,
) -> Any | None:
    """Load the complete (global) mount inventory; None when unavailable."""
    try:
        if inventory_semaphore is not None:
            async with inventory_semaphore:
                loaded = await _load_global_inventory_inner(mount_root, qbit_root, inventory_cache)
        else:
            loaded = await _load_global_inventory_inner(mount_root, qbit_root, inventory_cache)
    except Exception:
        return None
    if loaded is None or not getattr(loaded, "available", False):
        return None
    return loaded


async def _load_global_inventory_inner(
    mount_root: str, qbit_root: str, inventory_cache: Any | None
) -> Any | None:
    if inventory_cache is not None:
        return await inventory_cache.get(mount_root, qbit_root, force=True)
    return await asyncio.to_thread(build_library_inventory, mount_root, qbit_root)


async def _build_targeted_plan(
    qbit: Any,
    torrent: dict[str, Any],
    torrent_hash: str,
    manifest: list[dict[str, Any]] | None,
    qbit_root: str,
    mount_root: str,
    metadata_resolver: Any | None,
    inventory_semaphore: asyncio.Semaphore | None = None,
    *,
    refresh_rclone: Callable[..., Awaitable[Any]] | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    refresh_destination: bool = False,
    metrics: dict[str, Any] | None = None,
    metrics_prefix: str | None = None,
) -> tuple[dict[str, Any] | None, Any | None, str | None]:
    """Build a plan from a targeted inventory.

    Returns ``(plan, inventory, coverage_error)``:

    - ``plan`` built: coverage verified (``coverage_error is None``);
    - ``plan is None, coverage_error is None``: generic fallback signal
      (unresolvable/unavailable preliminary data) — caller may use the
      global inventory;
    - ``plan is None, coverage_error`` set: the targeted coverage is
      uncertain/truncated/incomplete or the locked destination refresh
      failed. Preparation may cross-check globally, but the locked phase
      must audit per-path or refuse — never mutate on this inventory.

    The destination parents come from a preliminary ``_torrent_plan`` (a
    pure function of torrent + manifest), so one targeted scan covers both
    the source files and the predicted destination files. The snapshot
    passed to ``build_organization_plan`` limits manifest fetches to this
    torrent, with ``owners_complete=False`` so the limited snapshot never
    proves a destination file unowned. With ``refresh_destination`` the
    destination ancestor chain is refreshed (parent-first, non-recursive)
    before scanning, making the destination listing definitive.

    The storage scan and the metadata pre-warm (from the preliminary plan)
    run concurrently; the plan build then resolves from the warmed cache.

    ``metrics_prefix`` ("preparation" / "preparationRetry" / "revalidation")
    stores this passage's scan/prewarm/plan timings under prefixed keys
    (e.g. ``preparationInventoryScanSeconds``) so preparation and locked
    revalidation measurements never overwrite each other. The legacy
    unprefixed keys keep their historical semantics: last passage wins.
    """
    if manifest is None:
        manifest = await _load_manifest(qbit, torrent_hash)
    if not manifest:
        return None, None, None
    dirs, resolvable = _targeted_scopes(torrent, manifest, qbit_root)
    if not resolvable:
        return None, None, None
    def _set_metric(key: str, value: Any) -> None:
        if metrics is None:
            return
        metrics[key] = value
        if metrics_prefix:
            metrics[f"{metrics_prefix}{key[:1].upper()}{key[1:]}"] = value

    try:
        preliminary = _torrent_plan(torrent, manifest, _normalize_qbit_root(qbit_root))
    except Exception:
        preliminary = None
    destination_parents: set[str] = set()
    if preliminary:
        for target_file in preliminary.get("targetFiles") or []:
            physical = _relative_to_qbit_root(
                str(preliminary.get("targetPath") or ""), str(target_file), qbit_root
            )
            if physical is None:
                return None, None, None
            parent = posixpath.dirname(physical)
            destination_parents.add(parent)
            dirs.add(parent)
    if refresh_destination and preliminary:
        dest_refresh_started = time.monotonic()
        if refresh_rclone is None:
            if metrics is not None:
                _dest_seconds = round(time.monotonic() - dest_refresh_started, 3)
                _set_metric("destinationRevalidationSeconds", _dest_seconds)
                _set_metric("destRefreshSeconds", _dest_seconds)
            return None, None, "destination_refresh_failed"
        # Progressive descent: a destination folder that does not exist yet
        # (new film/series/season) is confirmed absent from its freshly
        # refreshed parent listing instead of failing the whole refresh.
        confirmed_refresh_dirs: set[str] = set()
        for parent in sorted(destination_parents):
            refresh_error = await _refresh_destination_progressive(
                refresh_rclone,
                parent,
                torrent_hash,
                mount_root=mount_root,
                qbit_root=qbit_root,
                semaphore=rclone_semaphore,
                confirmed_dirs=confirmed_refresh_dirs,
                metrics=metrics,
            )
            if refresh_error is not None:
                if metrics is not None:
                    _dest_seconds = round(time.monotonic() - dest_refresh_started, 3)
                    _set_metric("destinationRevalidationSeconds", _dest_seconds)
                    _set_metric("destRefreshSeconds", _dest_seconds)
                return None, None, "destination_refresh_failed"
        if metrics is not None:
            _dest_seconds = round(time.monotonic() - dest_refresh_started, 3)
            _set_metric("destinationRevalidationSeconds", _dest_seconds)
            _set_metric("destRefreshSeconds", _dest_seconds)
    async def scan_inventory() -> Any:
        wait_seconds = 0.0
        scan_seconds = 0.0
        if inventory_semaphore is not None:
            wait_started = time.monotonic()
            async with inventory_semaphore:
                wait_seconds = time.monotonic() - wait_started
                scan_started = time.monotonic()
                scanned_inventory = await asyncio.to_thread(
                    build_targeted_inventory, mount_root, qbit_root, dirs
                )
                scan_seconds = time.monotonic() - scan_started
        else:
            scan_started = time.monotonic()
            scanned_inventory = await asyncio.to_thread(
                build_targeted_inventory, mount_root, qbit_root, dirs
            )
            scan_seconds = time.monotonic() - scan_started
        _set_metric("inventorySemaphoreWaitSeconds", round(wait_seconds, 3))
        _set_metric("scanSemaphoreWaitSeconds", round(wait_seconds, 3))
        _set_metric("inventoryScanSeconds", round(scan_seconds, 3))
        _set_metric("scanSeconds", round(scan_seconds, 3))
        return scanned_inventory

    async def prewarm_metadata() -> None:
        # Branch B of the preparation runs concurrently with the storage
        # scan (branch A): warm the resolver cache for the preliminary
        # entry so build_organization_plan hits it instead of waiting on
        # the network. Failures are not swallowed globally — the plan
        # build resolves again and surfaces them as before.
        if metadata_resolver is None or not preliminary:
            return
        kind = str(preliminary.get("kind") or "")
        if kind not in {"film", "series"}:
            return
        folder = str(preliminary.get("folder") or "")
        title = folder or str(preliminary.get("name") or "")
        year = folder.rsplit("(", 1)[-1].rstrip(")") if kind == "film" else None
        resolver_kind = "film" if kind == "film" else "series"
        prewarm_started = time.monotonic()
        cache_outcome: Any = "unknown"
        jellyfin_seconds: Any = None
        tmdb_seconds: Any = None
        semaphore_wait_seconds: Any = None
        try:
            resolve_with_outcome = getattr(metadata_resolver, "resolve_with_outcome", None)
            if callable(resolve_with_outcome):
                _result_value, outcome = await resolve_with_outcome(
                    title, resolver_kind, year
                )
                if isinstance(outcome, dict):
                    cache_outcome = outcome.get("cache") or "unknown"
                    jellyfin_seconds = outcome.get("jellyfinSeconds")
                    tmdb_seconds = outcome.get("tmdbSeconds")
                    semaphore_wait_seconds = outcome.get("semaphoreWaitSeconds")
            else:
                await metadata_resolver.resolve(title, resolver_kind, year)
        except Exception:
            # Suppressed exactly as before: the plan build resolves again.
            cache_outcome = "unknown"
            jellyfin_seconds = None
            tmdb_seconds = None
        if metrics is not None:
            prewarm_seconds = round(time.monotonic() - prewarm_started, 3)
            _set_metric("metadataPrewarmSeconds", prewarm_seconds)
            _set_metric("prewarmSeconds", prewarm_seconds)
            _set_metric(
                "metadataCacheOutcome",
                str(cache_outcome) if cache_outcome is not None else "unknown",
            )
            _set_metric("jellyfinMetadataSeconds", jellyfin_seconds)
            _set_metric("tmdbMetadataSeconds", tmdb_seconds)
            _set_metric("metadataSemaphoreWaitSeconds", semaphore_wait_seconds)

    scanned, _prewarmed = await asyncio.gather(scan_inventory(), prewarm_metadata())
    inventory = scanned
    coverage_error = _targeted_coverage_error(inventory, dirs)
    if coverage_error is not None:
        return None, inventory, coverage_error
    plan_started = time.monotonic()
    try:
        plan = await build_organization_plan(
            qbit,
            qbit_root,
            hashes=[torrent_hash],
            mount_root=mount_root,
            metadata_resolver=metadata_resolver,
            inventory=inventory,
            snapshot=([torrent], [manifest]),
            owners_complete=False,
            require_all_videos=True,
        )
    finally:
        _set_metric("planBuildSeconds", round(time.monotonic() - plan_started, 3))
    return plan, inventory, None


async def _prepare_organization(
    qbit: Any,
    torrent_hash: str,
    *,
    snapshot_torrent: dict[str, Any] | None,
    qbit_root: str,
    mount_root: str,
    inventory_cache: Any | None,
    metadata_resolver: Any | None,
    refresh_rclone: Callable[..., Awaitable[Any]] | None,
    verify_timeout_seconds: float,
    verify_poll_seconds: float,
    inventory_retry_delay_seconds: float = 2.0,
    progress_callback: Callable[..., Any] | None = None,
    targeted_inventory_enabled: bool = True,
    adaptive_poll_enabled: bool = True,
    inventory_semaphore: asyncio.Semaphore | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    started_mono: float | None = None,
    detection_mono: float | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Pre-lock preparation: refresh, targeted inventory, provisional plan.

    Runs WITHOUT the shared organize lock so network refreshes, inventory
    scans and metadata lookups never block a manual organization. Returns
    (terminal_result, None) for skips/failures decided during preparation,
    or (None, context) when a plan is ready for the locked apply phase —
    which re-reads and revalidates everything before mutating.
    """
    if not qbit_root or not mount_root:
        return _result(
            "skipped",
            "Racine qBittorrent ou montage média non configuré — rangement automatique refusé.",
            torrent_hash=torrent_hash,
            code="config_missing",
        ), None
    if refresh_rclone is None:
        return _result(
            "skipped",
            "Actualisation rclone indisponible — rangement automatique refusé.",
            torrent_hash=torrent_hash,
            code="rclone_refresh_unavailable",
        ), None

    fresh = await _fetch_torrent(qbit, torrent_hash)
    if fresh is None:
        return _result(
            "skipped",
            "Torrent introuvable — rangement automatique ignoré.",
            torrent_hash=torrent_hash,
            code="not_found",
        ), None
    name = str(fresh.get("name") or "Torrent")

    def skipped(reason: str, code: str, **extra: Any) -> dict[str, Any]:
        return _result(
            "skipped", reason, torrent_hash=torrent_hash, name=name, code=code, **extra
        )

    if _manual_stop(snapshot_torrent, fresh):
        return skipped(
            "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
            "manual_stop",
        ), None
    if _state(fresh) in _ABNORMAL_STATES:
        return skipped(
            f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
            "abnormal_state",
        ), None
    if _state(fresh) in _CHECKING_STATES:
        settled, reason = await _wait_until_settled(
            qbit,
            torrent_hash,
            timeout_seconds=verify_timeout_seconds,
            poll_seconds=verify_poll_seconds,
            adaptive=adaptive_poll_enabled,
        )
        if settled is None:
            return skipped(
                "Torrent introuvable — rangement automatique ignoré.", "not_found"
            ), None
        if reason:
            return skipped(
                "Vérification qBittorrent toujours en cours — rangement automatique ignoré.",
                reason,
            ), None
        fresh = settled
        name = str(fresh.get("name") or name)
        if _manual_stop(snapshot_torrent, fresh):
            return skipped(
                "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
                "manual_stop",
            ), None
        if _state(fresh) in _ABNORMAL_STATES:
            return skipped(
                f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
                "abnormal_state",
            ), None
    if not _is_complete(fresh):
        return skipped(
            f"Torrent incomplet ({_state(fresh) or 'état inconnu'}) — rangement automatique ignoré.",
            "incomplete",
        ), None

    # Per-workflow timing metrics (measurement only): rclone call records
    # plus scan/prewarm/plan durations are threaded through preparation
    # and the locked phase, then aggregated onto the result dict.
    metrics: dict[str, Any] = {"rcloneCalls": []}
    await _emit_progress(progress_callback, torrent_hash, "refreshing_source")
    manifest = await _load_manifest(qbit, torrent_hash)
    source_dir, source_recursive = await _source_refresh_target(
        qbit,
        fresh,
        torrent_hash,
        qbit_root,
        mount_root,
        files_payload=manifest,
    )
    # Ancestors are refreshed (and confirmed) root-first before the target:
    # a stale parent listing hides newly created folders from a targeted
    # refresh of the child alone. Slow or transiently failing rc refreshes
    # are retried per dir; only a persistent failure skips the organization.
    refresh_error = await _refresh_with_ancestors(
        refresh_rclone,
        source_dir,
        source_recursive,
        torrent_hash,
        "source",
        progress_callback=progress_callback,
        progress_stage="refreshing_source",
        semaphore=rclone_semaphore,
        metrics=metrics,
    )
    if refresh_error is not None:
        detail = (
            refresh_error.public_message
            if isinstance(refresh_error, QbitError)
            else _sanitize_reason(str(refresh_error))
        )
        logger.warning(
            "auto-organize[%s]: source refresh failed after %d attempts: %s",
            torrent_hash[:8],
            _REFRESH_ATTEMPTS,
            detail,
        )
        return _attach_timing_aggregates(
            skipped(
                "Actualisation rclone du dossier source impossible — rangement automatique ignoré.",
                "rclone_refresh_failed",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None

    # The refresh above took time: re-validate before building the plan.
    fresh = await _fetch_torrent(qbit, torrent_hash)
    if fresh is None:
        return _attach_timing_aggregates(
            skipped(
                "Torrent introuvable — rangement automatique ignoré.",
                "not_found",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None
    name = str(fresh.get("name") or name)
    if _manual_stop(snapshot_torrent, fresh):
        return _attach_timing_aggregates(
            skipped(
                "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
                "manual_stop",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None
    if _state(fresh) in _ABNORMAL_STATES:
        return _attach_timing_aggregates(
            skipped(
                f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
                "abnormal_state",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None
    if _state(fresh) in _CHECKING_STATES or not _is_complete(fresh):
        return _attach_timing_aggregates(
            skipped(
                f"Torrent incomplet ou en vérification ({_state(fresh) or 'état inconnu'}) — rangement automatique ignoré.",
                "incomplete",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None
    save_path_before_plan = _save_path(fresh)

    # Targeted inventory is the normal path for the real shared cache (and
    # when no cache is injected). An explicitly injected non-standard cache
    # keeps precedence as an inventory provider (legacy behaviour); the
    # targeted result is never published into the global cache.
    use_targeted = targeted_inventory_enabled and (
        inventory_cache is None or isinstance(inventory_cache, LibraryInventoryCache)
    )

    async def build_global_plan() -> tuple[dict[str, Any] | None, Any | None]:
        loaded = await _load_global_inventory(
            mount_root, qbit_root, inventory_cache, inventory_semaphore
        )
        if loaded is None:
            return None, None
        built = await build_organization_plan(
            qbit,
            qbit_root,
            hashes=[torrent_hash],
            mount_root=mount_root,
            metadata_resolver=metadata_resolver,
            inventory=loaded,
            require_all_videos=True,
        )
        return built, loaded

    def plan_missing(built: dict[str, Any] | None) -> bool:
        return bool(built) and any(
            str(item.get("hash") or "").lower() == torrent_hash
            for item in built.get("missingTorrents", [])
        )

    await _emit_progress(progress_callback, torrent_hash, "inventory")
    inventory_started = time.monotonic()
    plan: dict[str, Any] | None = None
    inventory: Any | None = None
    targeted_used = False
    try:
        if use_targeted:
            plan, inventory, _coverage_error = await _build_targeted_plan(
                qbit,
                fresh,
                torrent_hash,
                manifest,
                qbit_root,
                mount_root,
                metadata_resolver,
                inventory_semaphore,
                metrics=metrics,
                metrics_prefix="preparation",
            )
            targeted_used = plan is not None
            if plan is None:
                logger.info(
                    "auto-organize[%s]: phase=inventory mode=targeted_fallback "
                    "reason=%s duration_seconds=%.3f",
                    torrent_hash[:8],
                    _coverage_error or "targeted_unavailable",
                    time.monotonic() - inventory_started,
                )
        if plan is None:
            plan, inventory = await build_global_plan()
            if inventory is None:
                return _attach_timing_aggregates(
                    skipped(
                        "Inventaire du montage indisponible — rangement automatique refusé.",
                        "inventory_unavailable",
                        source_dirs=[source_dir],
                    ),
                    metrics,
                ), None
    except QbitError as exc:
        return _attach_timing_aggregates(
            _result(
                "failed",
                exc.public_message,
                torrent_hash=torrent_hash,
                name=name,
                code="plan_failed",
                source_dirs=[source_dir],
            ),
            metrics,
        ), None
    logger.info(
        "auto-organize[%s]: phase=inventory mode=%s duration_seconds=%.3f "
        "directories_scanned=%s files_inspected=%s global_fallback=%s",
        torrent_hash[:8],
        "targeted" if targeted_used else "global",
        time.monotonic() - inventory_started,
        getattr(inventory, "directories_scanned", "-"),
        getattr(inventory, "files_inspected", len(getattr(inventory, "files", []) or [])),
        not targeted_used,
    )

    await _emit_progress(progress_callback, torrent_hash, "analyzing")

    # Bounded retry: files may still be invisible right after the refresh
    # (stale VFS cache). Wait, refresh the ancestor chain again and rebuild
    # the inventory once; a targeted result that still reports missing
    # files gets one global-inventory cross-check before skipping.
    if plan_missing(plan):
        logger.warning(
            "auto-organize[%s]: files still missing after refresh; "
            "bounded retry in %.1fs with forced inventory rebuild",
            torrent_hash[:8],
            inventory_retry_delay_seconds,
        )
        await asyncio.sleep(max(0.0, inventory_retry_delay_seconds))
        retry_error = await _refresh_with_ancestors(
            refresh_rclone,
            source_dir,
            source_recursive,
            torrent_hash,
            "source-retry",
            progress_callback=progress_callback,
            progress_stage="refreshing_source",
            semaphore=rclone_semaphore,
            metrics=metrics,
        )
        if retry_error is None:
            await _emit_progress(progress_callback, torrent_hash, "inventory")
            retry_plan: dict[str, Any] | None = None
            retry_inventory: Any | None = None
            try:
                if targeted_used:
                    retry_plan, retry_inventory, _retry_coverage = await _build_targeted_plan(
                        qbit,
                        fresh,
                        torrent_hash,
                        manifest,
                        qbit_root,
                        mount_root,
                        metadata_resolver,
                        inventory_semaphore,
                        metrics=metrics,
                        metrics_prefix="preparationRetry",
                    )
                if retry_plan is None:
                    retry_plan, retry_inventory = await build_global_plan()
            except QbitError as exc:
                logger.warning(
                    "auto-organize[%s]: inventory retry plan failed, keeping first plan: %s",
                    torrent_hash[:8],
                    exc.public_message,
                )
                retry_plan = None
            if retry_plan is not None:
                await _emit_progress(progress_callback, torrent_hash, "analyzing")
                if targeted_used and plan_missing(retry_plan):
                    try:
                        global_plan, global_inventory = await build_global_plan()
                    except QbitError:
                        global_plan = None
                    if global_plan is not None and not plan_missing(global_plan):
                        logger.info(
                            "auto-organize[%s]: phase=inventory mode=global_fallback "
                            "reason=targeted_missing_after_retry",
                            torrent_hash[:8],
                        )
                        retry_plan, retry_inventory = global_plan, global_inventory
                        targeted_used = False
                plan = retry_plan
                inventory = retry_inventory

    entry, moved, skip = _select_entry(plan or {}, torrent_hash)
    if skip is not None:
        code, reason = skip
        return _attach_timing_aggregates(
            skipped(reason, code, source_dirs=[source_dir]), metrics
        ), None
    assert entry is not None
    target_path = str(entry.get("targetPath") or "")
    destination_dir = _precise_destination_dir(entry, qbit_root, mount_root)
    base_result: dict[str, Any] = {
        "torrent_hash": torrent_hash,
        "name": name,
        "source_dirs": [source_dir],
        "destination_dirs": [destination_dir],
        "target_path": target_path,
        "kind": str(entry.get("kind") or ""),
        # Set explicitly at each stage below: the media workflow must only
        # skip its own rclone refresh when a refresh was actually confirmed
        # (postRefreshOk), and must never recursively refresh the old
        # source folder once the move is confirmed (moveConfirmed).
        "moveConfirmed": False,
        "postRefreshOk": False,
    }
    destination_label = _destination_label(target_path, qbit_root)
    await _emit_progress(
        progress_callback,
        torrent_hash,
        "analyzing",
        destination_label=destination_label or None,
    )
    context = {
        "name": name,
        "save_path_before_plan": save_path_before_plan,
        "source_dir": source_dir,
        "source_recursive": source_recursive,
        "destination_dir": destination_dir,
        "destination_label": destination_label,
        "target_path": target_path,
        "base_result": base_result,
        "manifest": manifest,
        "use_targeted": use_targeted,
        "targeted_used": targeted_used,
        "started_mono": started_mono if started_mono is not None else time.monotonic(),
        "detection_mono": detection_mono,
        "timingMetrics": metrics,
    }
    return None, context


async def _apply_prepared_organization_inner(
    context: dict[str, Any],
    qbit: Any,
    torrent_hash: str,
    *,
    snapshot_torrent: dict[str, Any] | None,
    qbit_root: str,
    mount_root: str,
    inventory_cache: Any | None,
    metadata_resolver: Any | None,
    recheck: bool,
    refresh_rclone: Callable[..., Awaitable[Any]] | None,
    verify_timeout_seconds: float,
    verify_poll_seconds: float,
    resume_timeout_seconds: float = 30.0,
    progress_callback: Callable[..., Any] | None = None,
    adaptive_poll_enabled: bool = True,
    inventory_semaphore: asyncio.Semaphore | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    on_resume_confirmed: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Locked phase: revalidate everything, then mutate and force sharing.

    The plan prepared outside the lock is never applied blindly: the
    torrent is re-read, manual interventions and location changes abort,
    and the targeted plan (manifest, source + destination inventories,
    collisions) is rebuilt from fresh data before the first mutation.
    """
    name = str(context.get("name") or "Torrent")
    source_dir = str(context.get("source_dir") or "")
    destination_label = str(context.get("destination_label") or "") or None
    inner_started = time.monotonic()
    metrics = context.get("timingMetrics")
    if not isinstance(metrics, dict):
        metrics = {"rcloneCalls": []}
    context["timingMetrics"] = metrics
    _started_ctx = context.get("started_mono")
    if isinstance(_started_ctx, (int, float)) and not isinstance(_started_ctx, bool):
        _base_ctx = context.get("base_result")
        if isinstance(_base_ctx, dict):
            _base_ctx.setdefault(
                "preparationSeconds", round(inner_started - float(_started_ctx), 3)
            )

    def _detection_ref(fallback: float) -> float:
        for candidate in (context.get("detection_mono"), context.get("started_mono")):
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return float(candidate)
        return fallback

    def skipped(reason: str, code: str, **extra: Any) -> dict[str, Any]:
        return _result(
            "skipped", reason, torrent_hash=torrent_hash, name=name, code=code, **extra
        )

    await _emit_progress(
        progress_callback,
        torrent_hash,
        "analyzing",
        destination_label=destination_label,
    )
    latest = await _fetch_torrent(qbit, torrent_hash)
    if latest is None:
        return skipped(
            "Torrent introuvable — rangement automatique ignoré.",
            "not_found",
            source_dirs=[source_dir],
        )
    name = str(latest.get("name") or name)
    if _manual_stop(snapshot_torrent, latest):
        return skipped(
            "Arrêt manuel pendant l'analyse — rangement automatique ignoré.",
            "manual_stop",
            source_dirs=[source_dir],
        )
    if _state(latest) in _ABNORMAL_STATES:
        return skipped(
            f"État anormal ({_state(latest)}) — rangement automatique ignoré.",
            "abnormal_state",
            source_dirs=[source_dir],
        )
    if _state(latest) in _CHECKING_STATES or not _is_complete(latest):
        return skipped(
            f"Torrent incomplet ou en vérification ({_state(latest) or 'état inconnu'}) — rangement automatique ignoré.",
            "incomplete",
            source_dirs=[source_dir],
        )
    if _save_path(latest) != str(context.get("save_path_before_plan") or ""):
        return skipped(
            "Emplacement du torrent modifié pendant l'analyse — rangement automatique ignoré.",
            "location_changed",
            source_dirs=[source_dir],
        )

    # Rebuild the definitive plan under the lock from fresh reads: a manual
    # rename, a new destination collision or a manifest change during
    # preparation must be seen before any mutation. The fresh manifest is
    # fetched with a bounded retry — the preparation manifest is never
    # substituted when the fresh read fails.
    manifest_latest: list[dict[str, Any]] | None = None
    definitive_manifest: list[dict[str, Any]] | None = None
    coverage_error: str | None = None
    need_audit = not bool(context.get("use_targeted"))
    manifest_retry_delay = min(0.25, max(0.01, verify_poll_seconds))
    try:
        plan: dict[str, Any] | None = None
        if context.get("use_targeted"):
            manifest_latest = await _load_manifest_with_retry(
                qbit,
                torrent_hash,
                attempts=2,
                delay_seconds=manifest_retry_delay,
            )
            if manifest_latest is None:
                base = dict(context.get("base_result") or {})
                base["name"] = name
                return _result(
                    "failed",
                    "Manifeste qBittorrent indisponible lors de la revalidation — "
                    "rangement automatique abandonné sans mutation.",
                    code="manifest_unavailable",
                    **base,
                )
            definitive_manifest = manifest_latest
            plan, _inventory_latest, coverage_error = await _build_targeted_plan(
                qbit,
                latest,
                torrent_hash,
                manifest_latest,
                qbit_root,
                mount_root,
                metadata_resolver,
                inventory_semaphore,
                refresh_rclone=refresh_rclone,
                rclone_semaphore=rclone_semaphore,
                refresh_destination=True,
                metrics=metrics,
                metrics_prefix="revalidation",
            )
            if coverage_error == "destination_refresh_failed":
                return skipped(
                    "Actualisation rclone de la destination impossible lors de la "
                    "revalidation — rangement automatique ignoré sans mutation.",
                    "destination_refresh_failed",
                    source_dirs=[source_dir],
                    destination_dirs=[str(context.get("destination_dir") or "")],
                )
            if coverage_error is not None:
                need_audit = True
        if plan is None:
            loaded = await _load_global_inventory(
                mount_root, qbit_root, inventory_cache, inventory_semaphore
            )
            if loaded is None:
                return skipped(
                    "Inventaire du montage indisponible — rangement automatique refusé.",
                    "inventory_unavailable",
                    source_dirs=[source_dir],
                    destination_dirs=[str(context.get("destination_dir") or "")],
                )
            plan = await build_organization_plan(
                qbit,
                qbit_root,
                hashes=[torrent_hash],
                mount_root=mount_root,
                metadata_resolver=metadata_resolver,
                inventory=loaded,
                require_all_videos=True,
            )
            if definitive_manifest is None:
                definitive_manifest = await _load_manifest_with_retry(
                    qbit,
                    torrent_hash,
                    attempts=2,
                    delay_seconds=manifest_retry_delay,
                )
                if definitive_manifest is None:
                    base = dict(context.get("base_result") or {})
                    base["name"] = name
                    return _result(
                        "failed",
                        "Manifeste qBittorrent indisponible lors de la revalidation — "
                        "rangement automatique abandonné sans mutation.",
                        code="manifest_unavailable",
                        **base,
                    )
    except QbitError as exc:
        base = dict(context.get("base_result") or {})
        base["name"] = name
        return _result(
            "failed",
            exc.public_message,
            code="plan_failed",
            **base,
        )

    entry, moved, skip = _select_entry(plan or {}, torrent_hash)
    if skip is not None:
        code, reason = skip
        return skipped(
            reason,
            code,
            source_dirs=[source_dir],
            destination_dirs=[str(context.get("destination_dir") or "")],
        )
    assert entry is not None
    target_path = str(entry.get("targetPath") or "")
    destination_dir = _precise_destination_dir(entry, qbit_root, mount_root)
    destination_label = _destination_label(target_path, qbit_root) or destination_label
    base_result: dict[str, Any] = dict(context.get("base_result") or {})
    base_result.update(
        {
            "torrent_hash": torrent_hash,
            "name": name,
            "source_dirs": [source_dir],
            "destination_dirs": [destination_dir],
            "target_path": target_path,
            "kind": str(entry.get("kind") or ""),
            "moveConfirmed": False,
            "postRefreshOk": False,
        }
    )
    base_result.pop("postRefreshError", None)

    paused_started: float | None = None
    _paused_finished = False

    def _finish_paused(forced: bool) -> None:
        # Split pause timing: the pause POST and its confirmation wait are
        # measured inside apply_organization_plan (renameMetrics); the
        # confirmed-pause duration runs from that confirmation up to the
        # confirmed forced resume. When the torrent is left paused after
        # a failure, the final pause duration is by definition unknown:
        # pausedDurationSeconds stays None (never a partial duration
        # presented as final) with pausedDurationComplete=False.
        nonlocal _paused_finished
        if _paused_finished:
            return
        _paused_finished = True
        rename_metrics = base_result.get("renameMetrics") or {}
        def _num(key: str) -> float:
            value = rename_metrics.get(key) if isinstance(rename_metrics, dict) else None
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
        pause_post = _num("pausePostSeconds")
        pause_wait = _num("pauseWaitSeconds")
        base_result["pauseRequestSeconds"] = round(pause_post, 3)
        base_result["pauseConfirmationWaitSeconds"] = round(pause_wait, 3)
        if not moved:
            base_result["pausedDurationSeconds"] = 0.0
            base_result["pausedDurationComplete"] = True
            return
        if not forced or paused_started is None:
            base_result["pausedDurationSeconds"] = None
            base_result["pausedDurationComplete"] = False
            return
        confirmed_at = paused_started + pause_post + pause_wait
        base_result["pausedDurationSeconds"] = round(
            max(0.0, time.monotonic() - confirmed_at), 3
        )
        base_result["pausedDurationComplete"] = True

    def _capture_rename_metrics(apply_result_capture: dict[str, Any]) -> None:
        items = apply_result_capture.get("results") or []
        chosen: dict[str, Any] | None = None
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            rename_metrics = item.get("renameMetrics")
            if not isinstance(rename_metrics, dict):
                continue
            item_hash = str(item.get("hash") or item.get("torrent_hash") or "").lower()
            if not item_hash or item_hash == torrent_hash:
                chosen = item
                break
            if chosen is None:
                chosen = item
        if chosen is None:
            return
        rename_metrics = chosen.get("renameMetrics")
        if not isinstance(rename_metrics, dict):
            return
        base_result["renameMetrics"] = dict(rename_metrics)
        for source_key, flat_key in (
            ("fileOps", "renameFileOps"),
            ("folderOps", "renameFolderOps"),
            ("tempOps", "renameTempOps"),
            ("postsAttempted", "renamePostsAttempted"),
            ("postSeconds", "renamePostSeconds"),
            ("filesCalls", "renameFilesCalls"),
            ("immediateConfirmations", "renameImmediateConfirmations"),
            ("extraPolls", "renameExtraPolls"),
            ("waitSeconds", "renameWaitSeconds"),
            ("sleepSeconds", "renameSleepSeconds"),
        ):
            if source_key in rename_metrics:
                base_result[flat_key] = rename_metrics[source_key]

    if need_audit:
        # The inventory used for this plan cannot prove presence/absence
        # (uncertain/truncated/incomplete targeted coverage, or the global
        # walk which silently skips unreadable dirs): audit the exact
        # source and destination paths before trusting the plan.
        if definitive_manifest is None:
            return _result(
                "failed",
                "Manifeste qBittorrent indisponible lors de la revalidation — "
                "rangement automatique abandonné sans mutation.",
                code="manifest_unavailable",
                **base_result,
            )
        audit_started = time.monotonic()
        audit_code = await asyncio.to_thread(
            _audit_entry_paths, entry, latest, definitive_manifest, mount_root, qbit_root
        )
        audit_seconds = round(time.monotonic() - audit_started, 3)
        metrics["auditSeconds"] = audit_seconds
        base_result["auditSeconds"] = audit_seconds
        if audit_code == "collision":
            return skipped(
                "Collision de destination vérifiée sur le montage — rangement automatique ignoré.",
                "collision",
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )
        if audit_code is not None:
            return skipped(
                "Inventaire du montage incertain lors de la revalidation — rangement automatique refusé sans mutation.",
                audit_code,
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )

    def _final_state_skip(candidate: dict[str, Any]) -> dict[str, Any] | None:
        """Abort result when a fresh torrent read vetoes the mutation."""
        if _manual_stop(snapshot_torrent, candidate):
            return skipped(
                "Arrêt manuel pendant la revalidation — rangement automatique ignoré.",
                "manual_stop",
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )
        if _state(candidate) in _ABNORMAL_STATES:
            return skipped(
                f"État anormal ({_state(candidate)}) — rangement automatique ignoré.",
                "abnormal_state",
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )
        if _state(candidate) in _CHECKING_STATES or not _is_complete(candidate):
            return skipped(
                f"Torrent incomplet ou en vérification ({_state(candidate) or 'état inconnu'}) — rangement automatique ignoré.",
                "incomplete",
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )
        if _save_path(candidate) != str(context.get("save_path_before_plan") or "") or _save_path(
            candidate
        ) != _save_path(latest):
            return skipped(
                "Emplacement du torrent modifié pendant la revalidation — rangement automatique ignoré.",
                "location_changed",
                source_dirs=[source_dir],
                destination_dirs=[destination_dir],
            )
        return None

    # Fresh read after the definitive plan rebuild, then the final manifest
    # fetch + fingerprint comparison, then — critically — the torrent state
    # is read and validated one last time *after* that manifest fetch: a
    # manual pause landing during the manifest retrieval itself must still
    # abort before the first mutation.
    final = await _fetch_torrent(qbit, torrent_hash)
    if final is None:
        return skipped(
            "Torrent introuvable — rangement automatique ignoré.",
            "not_found",
            source_dirs=[source_dir],
            destination_dirs=[destination_dir],
        )
    name = str(final.get("name") or name)
    base_result["name"] = name
    state_skip = _final_state_skip(final)
    if state_skip is not None:
        return state_skip
    manifest_final = await _load_manifest_with_retry(
        qbit,
        torrent_hash,
        attempts=2,
        delay_seconds=manifest_retry_delay,
    )
    if manifest_final is None:
        return _result(
            "failed",
            "Manifeste qBittorrent indisponible lors de la revalidation finale — "
            "rangement automatique abandonné sans mutation.",
            code="manifest_unavailable",
            **base_result,
        )
    if definitive_manifest is not None and _manifest_fingerprint(
        manifest_final
    ) != _manifest_fingerprint(definitive_manifest):
        return skipped(
            "Manifeste du torrent modifié pendant la revalidation — rangement automatique ignoré.",
            "manifest_changed",
            source_dirs=[source_dir],
            destination_dirs=[destination_dir],
        )
    final = await _fetch_torrent(qbit, torrent_hash)
    if final is None:
        return skipped(
            "Torrent introuvable — rangement automatique ignoré.",
            "not_found",
            source_dirs=[source_dir],
            destination_dirs=[destination_dir],
        )
    name = str(final.get("name") or name)
    base_result["name"] = name
    state_skip = _final_state_skip(final)
    if state_skip is not None:
        return state_skip
    latest = final

    def unconfirmed_reason(phase: str) -> str:
        # Only a torrent we actually moved was paused (apply confirms the
        # pause before mutating). For an already-organized torrent nothing
        # paused it on our behalf, so never claim a pause we did not verify.
        if moved:
            return f"{phase} — torrent laissé en pause, aucune reprise."
        return f"{phase} — aucune reprise forcée effectuée, état du torrent inchangé."

    base_result["lockedRevalidationSeconds"] = round(time.monotonic() - inner_started, 3)
    metrics["lockedRevalidationSeconds"] = base_result["lockedRevalidationSeconds"]

    if moved:
        # The recheck (when enabled) is triggered and explicitly awaited by
        # this wrapper after the move is confirmed, instead of relying on
        # apply_organization_plan reporting it as merely requested.
        filtered_plan = {"entries": [entry], "warnings": plan.get("warnings", [])}

        async def _apply_progress(event: dict[str, Any]) -> None:
            stage_by_event = {
                "pausing": "pausing",
                # The organizer reports one "moving" phase covering the
                # renames and the location change: renames come first, the
                # location change itself is published by _on_set_location.
                "moving": "renaming",
                "rechecking": "rechecking",
                "verification": "verifying",
            }
            mapped = stage_by_event.get(str(event.get("stage") or ""))
            if mapped:
                await _emit_progress(
                    progress_callback,
                    torrent_hash,
                    mapped,
                    destination_label=destination_label or None,
                )

        moving_published = False

        async def _on_set_location(hashes: Any, path: Any) -> None:
            nonlocal moving_published
            moving_published = True
            await _emit_progress(
                progress_callback,
                torrent_hash,
                "moving",
                destination_label=destination_label or None,
            )

        await _emit_progress(
            progress_callback,
            torrent_hash,
            "pausing",
            destination_label=destination_label or None,
        )
        paused_started = time.monotonic()
        apply_result = await apply_organization_plan(
            _SetLocationProgressQbit(qbit, _on_set_location),
            filtered_plan,
            progress=_apply_progress,
            recheck=False,
        )
        _capture_rename_metrics(apply_result)
        if int(apply_result.get("organized") or 0) != 1 or int(
            apply_result.get("failed") or 0
        ):
            _finish_paused(False)
            failure = next(
                (
                    item
                    for item in apply_result.get("results", [])
                    if not item.get("success")
                ),
                {},
            )
            return _result(
                "failed",
                str(
                    failure.get("error")
                    or "Rangement automatique échoué — torrent laissé en pause."
                ),
                code="apply_failed",
                **base_result,
            )
        if not moving_published:
            # Rename-only plan (currentPath == targetPath): no setLocation
            # call happens, publish "moving" once the renames are done.
            await _emit_progress(
                progress_callback,
                torrent_hash,
                "moving",
                destination_label=destination_label or None,
            )

    await _emit_progress(
        progress_callback,
        torrent_hash,
        "verifying",
        destination_label=destination_label or None,
    )
    verified, verify_reason = await _verify_moved(
        qbit,
        torrent_hash,
        expected_save_path=target_path,
        expected_files=set(entry.get("targetFiles") or []),
        timeout_seconds=verify_timeout_seconds,
        poll_seconds=verify_poll_seconds,
        snapshot_torrent=snapshot_torrent,
        manual_stop_applies=not moved,
        adaptive=adaptive_poll_enabled,
    )
    if verify_reason == "manual_stop":
        return skipped(
            "Arrêt manuel pendant la vérification — rangement automatique ignoré.",
            "manual_stop",
            source_dirs=[source_dir],
            destination_dirs=[destination_dir],
        )
    if verified is None or verify_reason:
        _finish_paused(False)
        return _result(
            "failed",
            unconfirmed_reason("Déplacement non confirmé par qBittorrent"),
            code=f"move_not_confirmed:{verify_reason or 'unknown'}",
            **base_result,
        )
    if moved:
        base_result["moveConfirmed"] = True

    if recheck:
        await _emit_progress(
            progress_callback,
            torrent_hash,
            "rechecking",
            destination_label=destination_label or None,
        )
        try:
            await qbit.recheck_many([torrent_hash])
        except Exception as exc:
            detail = (
                exc.public_message
                if isinstance(exc, QbitError)
                else _sanitize_reason(str(exc))
            )
            logger.warning(
                "auto-organize[%s]: recheck request failed: %s",
                torrent_hash[:8],
                detail,
            )
            _finish_paused(False)
            return _result(
                "failed",
                unconfirmed_reason("Revérification demandée mais non confirmée"),
                code="recheck_request_failed",
                **base_result,
            )
        verified, verify_reason = await _verify_moved(
            qbit,
            torrent_hash,
            expected_save_path=target_path,
            expected_files=set(entry.get("targetFiles") or []),
            timeout_seconds=verify_timeout_seconds,
            poll_seconds=verify_poll_seconds,
            require_recheck_cycle=True,
            adaptive=adaptive_poll_enabled,
        )
        if verified is None or verify_reason:
            _finish_paused(False)
            return _result(
                "failed",
                unconfirmed_reason("Revérification non confirmée par qBittorrent"),
                code=f"move_not_confirmed:{verify_reason or 'unknown'}",
                **base_result,
            )

    async def _post_move_refresh() -> tuple[Any, Any, float, float, float]:
        """Destination + source-ancestor refresh; errors are values, not raises.

        Returns ``(dest_error, source_error, dest_seconds, source_seconds,
        total_seconds)`` measured inside this task: the destination chain
        duration, the source-ancestor chain duration, and the total task
        duration (task start to task end).
        """
        task_started = time.monotonic()
        try:
            dest_error = await _refresh_with_ancestors(
                refresh_rclone,  # type: ignore[arg-type]
                destination_dir,
                True,
                torrent_hash,
                "post-move-destination",
                progress_callback=progress_callback,
                progress_stage="refreshing_destination",
                semaphore=rclone_semaphore,
                metrics=metrics,
            )
        except Exception as exc:  # defensive: refresh must never mask the resume outcome
            dest_error = exc
        dest_seconds = time.monotonic() - task_started
        source_started = time.monotonic()
        try:
            source_error = await _refresh_with_ancestors(
                refresh_rclone,  # type: ignore[arg-type]
                source_dir,
                bool(context.get("source_recursive")),
                torrent_hash,
                "post-move-source",
                include_target=False,
                progress_callback=progress_callback,
                progress_stage="refreshing_destination",
                semaphore=rclone_semaphore,
                metrics=metrics,
            )
        except Exception as exc:
            source_error = exc
        source_seconds = time.monotonic() - source_started
        total_seconds = time.monotonic() - task_started
        return dest_error, source_error, dest_seconds, source_seconds, total_seconds

    resume_started = time.monotonic()
    if moved:
        # Forced sharing must not wait for the rclone refresh: after the
        # move (and any recheck) is confirmed, resume and the destination
        # refresh run in parallel and their outcomes are aggregated. A
        # refresh failure never cancels a confirmed resume; it is reported
        # via postRefreshOk so the media workflow retries it there.
        await _emit_progress(
            progress_callback,
            torrent_hash,
            "resuming",
            destination_label=destination_label or None,
            active_stages=["resuming", "refreshing_destination"],
        )
        refresh_task = asyncio.create_task(_post_move_refresh())
        _parallel_state = {"resume_confirmed": False}

        def _on_refresh_done(done_task: asyncio.Task) -> None:
            if done_task.cancelled() or _parallel_state["resume_confirmed"]:
                return
            if progress_callback is None:
                return
            try:
                outcome = progress_callback(
                    torrent_hash,
                    "refreshing_destination",
                    active_stages=["resuming"],
                )
                if inspect.isawaitable(outcome):
                    outcome.close()  # type: ignore[attr-defined]
            except Exception:
                pass

        refresh_task.add_done_callback(_on_refresh_done)
        try:
            forced, resume_reason = await _resume_and_confirm_forced(
                qbit,
                torrent_hash,
                expected_save_path=target_path,
                timeout_seconds=resume_timeout_seconds,
                poll_seconds=verify_poll_seconds,
                adaptive=adaptive_poll_enabled,
            )
            # Measure the confirmed resume immediately, before waiting for
            # the parallel rclone refresh to finish.
            base_result["resumeDurationSeconds"] = round(
                time.monotonic() - resume_started, 3
            )
            if forced:
                seeded_base = context.get("started_mono")
                _seed_ref = float(seeded_base) if isinstance(seeded_base, (int, float)) else resume_started
                base_result["timeToSeedSeconds"] = round(time.monotonic() - _seed_ref, 3)
                base_result["detectionToSeedSeconds"] = round(
                    time.monotonic() - _detection_ref(resume_started), 3
                )
                _finish_paused(True)
                _parallel_state["resume_confirmed"] = True
                if on_resume_confirmed is not None:
                    with contextlib.suppress(Exception):
                        on_resume_confirmed()
                if not refresh_task.done():
                    await _emit_progress(
                        progress_callback,
                        torrent_hash,
                        "refreshing_destination",
                        active_stages=["refreshing_destination"],
                    )
            (
                dest_error,
                source_error,
                dest_refresh_seconds,
                source_refresh_seconds,
                total_refresh_seconds,
            ) = await refresh_task
            base_result["refreshDurationSeconds"] = round(total_refresh_seconds, 3)
            base_result["destinationRefreshSeconds"] = round(dest_refresh_seconds, 3)
            base_result["sourceCleanupRefreshSeconds"] = round(source_refresh_seconds, 3)
        except asyncio.CancelledError:
            refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await refresh_task
            raise
        base_result["postRefreshOk"] = dest_error is None and source_error is None
        first_post_error = dest_error or source_error
        if first_post_error is not None:
            base_result["postRefreshError"] = _sanitize_reason(
                first_post_error.public_message
                if isinstance(first_post_error, QbitError)
                else str(first_post_error)
            )
            logger.warning(
                "auto-organize[%s]: post-move refresh failed; media workflow will retry",
                torrent_hash[:8],
            )
    else:
        # Already organized: the confirmed pre-plan refresh (ancestors +
        # target) is the refresh covering this torrent's current location.
        base_result["postRefreshOk"] = True
        await _emit_progress(
            progress_callback,
            torrent_hash,
            "resuming",
            destination_label=destination_label or None,
        )
        forced, resume_reason = await _resume_and_confirm_forced(
            qbit,
            torrent_hash,
            expected_save_path=target_path,
            timeout_seconds=resume_timeout_seconds,
            poll_seconds=verify_poll_seconds,
            adaptive=adaptive_poll_enabled,
        )
        base_result["resumeDurationSeconds"] = round(
            time.monotonic() - resume_started, 3
        )
        base_result["refreshDurationSeconds"] = 0.0
        base_result["destinationRefreshSeconds"] = 0.0
        base_result["sourceCleanupRefreshSeconds"] = 0.0
        if forced:
            seeded_base = context.get("started_mono")
            _seed_ref = float(seeded_base) if isinstance(seeded_base, (int, float)) else resume_started
            base_result["timeToSeedSeconds"] = round(time.monotonic() - _seed_ref, 3)
            base_result["detectionToSeedSeconds"] = round(
                time.monotonic() - _detection_ref(resume_started), 3
            )
            if on_resume_confirmed is not None:
                with contextlib.suppress(Exception):
                    on_resume_confirmed()
    logger.info(
        "auto-organize[%s]: phase=resume duration_seconds=%.3f "
        "time_to_seed_seconds=%s refresh_seconds=%s forced=%s",
        torrent_hash[:8],
        base_result.get("resumeDurationSeconds", round(time.monotonic() - resume_started, 3)),
        base_result.get("timeToSeedSeconds"),
        base_result.get("refreshDurationSeconds"),
        forced,
    )
    if not forced:
        _finish_paused(False)
        if "pause_unconfirmed" in resume_reason:
            reason = (
                "Torrent rangé mais partage forcé non confirmé et remise en pause "
                "non confirmée — vérifier manuellement l'état du torrent."
            )
        else:
            reason = (
                "Torrent rangé mais partage forcé non confirmé — torrent laissé "
                "en pause (état vérifié)."
            )
        return _result(
            "partial_failure",
            reason,
            code=f"forced_sharing:{resume_reason}",
            **base_result,
        )

    _finish_paused(bool(forced))
    return _result(
        "already_organized" if not moved else "organized",
        "Torrent déjà rangé — partage forcé activé."
        if not moved
        else "Torrent rangé — partage forcé activé.",
        **base_result,
    )


async def _apply_prepared_organization(
    context: dict[str, Any],
    qbit: Any,
    torrent_hash: str,
    *,
    snapshot_torrent: dict[str, Any] | None,
    qbit_root: str,
    mount_root: str,
    inventory_cache: Any | None,
    metadata_resolver: Any | None,
    recheck: bool,
    refresh_rclone: Callable[..., Awaitable[Any]] | None,
    verify_timeout_seconds: float,
    verify_poll_seconds: float,
    resume_timeout_seconds: float = 30.0,
    progress_callback: Callable[..., Any] | None = None,
    adaptive_poll_enabled: bool = True,
    inventory_semaphore: asyncio.Semaphore | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    organize_lock: asyncio.Lock | None = None,
) -> dict[str, Any]:
    """Acquire the mutation lock for the locked phase, then release it.

    The lock is released as soon as the move coherence and the forced
    sharing are confirmed (via ``on_resume_confirmed``), without waiting
    for the parallel post-move rclone refresh tail: that refresh is a
    read-only listing, and the next locked revalidation refreshes its own
    destination ancestors before trusting any listing — so no concurrent
    mutation can hide behind the still-running refresh. On every other
    exit (including cancellation) the finally clause releases the lock.
    With ``organize_lock=None`` the caller already holds the lock (compat
    path) and nothing is acquired or released here.
    """
    if organize_lock is None:
        compat_result = await _apply_prepared_organization_inner(
            context,
            qbit,
            torrent_hash,
            snapshot_torrent=snapshot_torrent,
            qbit_root=qbit_root,
            mount_root=mount_root,
            inventory_cache=inventory_cache,
            metadata_resolver=metadata_resolver,
            recheck=recheck,
            refresh_rclone=refresh_rclone,
            verify_timeout_seconds=verify_timeout_seconds,
            verify_poll_seconds=verify_poll_seconds,
            resume_timeout_seconds=resume_timeout_seconds,
            progress_callback=progress_callback,
            adaptive_poll_enabled=adaptive_poll_enabled,
            inventory_semaphore=inventory_semaphore,
            rclone_semaphore=rclone_semaphore,
        )
        if isinstance(compat_result, dict):
            compat_result.setdefault("lockWaitSeconds", 0.0)
            compat_result.setdefault("lockHeldSeconds", 0.0)
            # preparationSeconds is setdefault-ed in the inner phase at
            # entry from the context started_mono (compat path).
        return compat_result
    lock_emit_started = time.monotonic()
    await _emit_progress(progress_callback, torrent_hash, "waiting_lock")
    await organize_lock.acquire()
    lock_acquired_at = time.monotonic()
    released = False
    released_at: float | None = None

    def _release() -> None:
        nonlocal released, released_at
        if not released:
            released = True
            released_at = time.monotonic()
            organize_lock.release()

    locked_result: dict[str, Any] | None = None
    try:
        locked_result = await _apply_prepared_organization_inner(
            context,
            qbit,
            torrent_hash,
            snapshot_torrent=snapshot_torrent,
            qbit_root=qbit_root,
            mount_root=mount_root,
            inventory_cache=inventory_cache,
            metadata_resolver=metadata_resolver,
            recheck=recheck,
            refresh_rclone=refresh_rclone,
            verify_timeout_seconds=verify_timeout_seconds,
            verify_poll_seconds=verify_poll_seconds,
            resume_timeout_seconds=resume_timeout_seconds,
            progress_callback=progress_callback,
            adaptive_poll_enabled=adaptive_poll_enabled,
            inventory_semaphore=inventory_semaphore,
            rclone_semaphore=rclone_semaphore,
            on_resume_confirmed=_release,
        )
    finally:
        _release()
    if isinstance(locked_result, dict):
        locked_result["lockWaitSeconds"] = round(lock_acquired_at - lock_emit_started, 3)
        locked_result["lockHeldSeconds"] = round(
            (released_at if released_at is not None else time.monotonic()) - lock_acquired_at,
            3,
        )
        if "lockedRevalidationSeconds" not in locked_result:
            # Early locked exits (before the pre-mutation stamp): the whole
            # locked inner run up to this return was revalidation work.
            locked_result["lockedRevalidationSeconds"] = locked_result["lockHeldSeconds"]
        _started_ctx = context.get("started_mono")
        if isinstance(_started_ctx, (int, float)) and not isinstance(_started_ctx, bool):
            locked_result["preparationSeconds"] = round(
                lock_emit_started - float(_started_ctx), 3
            )
    return locked_result  # type: ignore[return-value]


async def _organize_locked(
    qbit: Any,
    torrent_hash: str,
    *,
    snapshot_torrent: dict[str, Any] | None,
    qbit_root: str,
    mount_root: str,
    inventory_cache: Any | None,
    metadata_resolver: Any | None,
    recheck: bool,
    refresh_rclone: Callable[..., Awaitable[Any]] | None,
    verify_timeout_seconds: float,
    verify_poll_seconds: float,
    resume_timeout_seconds: float,
    inventory_retry_delay_seconds: float = 2.0,
    progress_callback: Callable[..., Any] | None = None,
    targeted_inventory_enabled: bool = True,
    adaptive_poll_enabled: bool = True,
    inventory_semaphore: asyncio.Semaphore | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    detection_mono: float | None = None,
) -> dict[str, Any]:
    """Backward-compatible entry: prepare (pre-lock) then apply (locked).

    Callers that already hold the organize lock keep the historical
    behaviour; ``organize_completed_torrent`` is the preferred entry point
    and now prepares before acquiring the lock.
    """
    terminal, context = await _prepare_organization(
        qbit,
        torrent_hash,
        snapshot_torrent=snapshot_torrent,
        qbit_root=qbit_root,
        mount_root=mount_root,
        inventory_cache=inventory_cache,
        metadata_resolver=metadata_resolver,
        refresh_rclone=refresh_rclone,
        verify_timeout_seconds=verify_timeout_seconds,
        verify_poll_seconds=verify_poll_seconds,
        inventory_retry_delay_seconds=inventory_retry_delay_seconds,
        progress_callback=progress_callback,
        targeted_inventory_enabled=targeted_inventory_enabled,
        adaptive_poll_enabled=adaptive_poll_enabled,
        inventory_semaphore=inventory_semaphore,
        rclone_semaphore=rclone_semaphore,
        detection_mono=detection_mono,
    )
    if terminal is not None:
        return terminal
    assert context is not None
    return await _apply_prepared_organization(
        context,
        qbit,
        torrent_hash,
        snapshot_torrent=snapshot_torrent,
        qbit_root=qbit_root,
        mount_root=mount_root,
        inventory_cache=inventory_cache,
        metadata_resolver=metadata_resolver,
        recheck=recheck,
        refresh_rclone=refresh_rclone,
        verify_timeout_seconds=verify_timeout_seconds,
        verify_poll_seconds=verify_poll_seconds,
        resume_timeout_seconds=resume_timeout_seconds,
        progress_callback=progress_callback,
        adaptive_poll_enabled=adaptive_poll_enabled,
        inventory_semaphore=inventory_semaphore,
        rclone_semaphore=rclone_semaphore,
    )

async def organize_completed_torrent(
    qbit: Any,
    torrent_hash: str,
    *,
    snapshot_torrent: dict[str, Any] | None = None,
    organize_lock: asyncio.Lock | None = None,
    qbit_root: str = "",
    mount_root: str = "",
    inventory_cache: Any | None = None,
    metadata_resolver: Any | None = None,
    recheck: bool = False,
    refresh_rclone: Callable[..., Awaitable[Any]] | None = None,
    verify_timeout_seconds: float = 180.0,
    verify_poll_seconds: float = 2.0,
    resume_timeout_seconds: float = 30.0,
    inventory_retry_delay_seconds: float = 2.0,
    progress_callback: Callable[..., Any] | None = None,
    targeted_inventory_enabled: bool = True,
    adaptive_poll_enabled: bool = True,
    inventory_semaphore: asyncio.Semaphore | None = None,
    rclone_semaphore: asyncio.Semaphore | None = None,
    detection_mono: float | None = None,
) -> dict[str, Any]:
    """Organize one just-completed torrent, then force its sharing.

    Preparation (fresh reads, source refresh, targeted inventory, metadata,
    provisional plan) runs outside the shared organize lock; only the
    revalidation + mutation phase holds it, so a manual organization is
    never blocked by network-bound preparation. Always returns a result
    dict (errors are isolated per torrent and never propagate, except
    cancellation).
    """
    normalized_hash = str(torrent_hash or "").lower()
    started_mono = time.monotonic()
    # Preparation runs outside the organize lock: publish "preparing" (not
    # "waiting_lock") here. waiting_lock is emitted only by the apply
    # wrapper when actually acquiring the lock.
    await _emit_progress(
        progress_callback,
        normalized_hash,
        "preparing",
        name=str((snapshot_torrent or {}).get("name") or "") or None,
    )
    result: dict[str, Any] | None = None
    context_ref: dict[str, Any] | None = None
    try:
        with request_stats_scope() as stats:
            try:
                terminal, context = await _prepare_organization(
                    qbit,
                    normalized_hash,
                    snapshot_torrent=snapshot_torrent,
                    qbit_root=qbit_root,
                    mount_root=mount_root,
                    inventory_cache=inventory_cache,
                    metadata_resolver=metadata_resolver,
                    refresh_rclone=refresh_rclone,
                    verify_timeout_seconds=max(0.0, verify_timeout_seconds),
                    verify_poll_seconds=max(0.01, verify_poll_seconds),
                    inventory_retry_delay_seconds=max(0.0, inventory_retry_delay_seconds),
                    progress_callback=progress_callback,
                    targeted_inventory_enabled=targeted_inventory_enabled,
                    adaptive_poll_enabled=adaptive_poll_enabled,
                    inventory_semaphore=inventory_semaphore,
                    rclone_semaphore=rclone_semaphore,
                    started_mono=started_mono,
                    detection_mono=detection_mono,
                )
                context_ref = context
                if terminal is not None:
                    result = terminal
                else:
                    assert context is not None
                    # The apply wrapper acquires the lock itself and releases it as
                    # soon as the move + forced sharing are confirmed, without
                    # waiting for the parallel rclone refresh tail.
                    result = await _apply_prepared_organization(
                        context,
                        qbit,
                        normalized_hash,
                        snapshot_torrent=snapshot_torrent,
                        qbit_root=qbit_root,
                        mount_root=mount_root,
                        inventory_cache=inventory_cache,
                        metadata_resolver=metadata_resolver,
                        recheck=recheck,
                        refresh_rclone=refresh_rclone,
                        verify_timeout_seconds=max(0.0, verify_timeout_seconds),
                        verify_poll_seconds=max(0.01, verify_poll_seconds),
                        resume_timeout_seconds=max(0.0, resume_timeout_seconds),
                        progress_callback=progress_callback,
                        adaptive_poll_enabled=adaptive_poll_enabled,
                        inventory_semaphore=inventory_semaphore,
                        rclone_semaphore=rclone_semaphore,
                        organize_lock=organize_lock,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # isolate: one torrent must never break the batch
                logger.exception("auto-organize[%s] crashed", normalized_hash[:8])
                detail = (
                    exc.public_message
                    if isinstance(exc, QbitError)
                    else _sanitize_reason(str(exc))
                )
                result = _result(
                    "failed",
                    detail,
                    torrent_hash=normalized_hash,
                    name=str((snapshot_torrent or {}).get("name") or "Torrent"),
                    code="unexpected_error",
                )
            # Snapshot request counts and timing aggregates before the
            # terminal progress emit below. Measurement only: failures
            # here must never break organization.
            if isinstance(result, dict):
                snapshot: dict[str, Any] = {}
                with contextlib.suppress(Exception):
                    snapshot = stats.snapshot()
                    result["qbitRequestCounts"] = snapshot.get("qbit") or {}
                    result["rcloneRequestCounts"] = snapshot.get("rclone") or {}
                    result["rcloneCoalescedCalls"] = (
                        snapshot.get("rcloneCoalescedCalls") or 0
                    )
                    result["rcloneFollowerWaitSeconds"] = (
                        snapshot.get("rcloneFollowerWaitSeconds") or 0.0
                    )
                _ctx_metrics = (
                    context_ref.get("timingMetrics")
                    if isinstance(context_ref, dict)
                    else None
                )
                if isinstance(_ctx_metrics, dict):
                    with contextlib.suppress(Exception):
                        _attach_timing_aggregates(
                            result, _ctx_metrics, physical_snapshot=snapshot
                        )
                _physical = result.get("rclonePhysicalCalls")
                if not isinstance(_physical, (int, float)) or isinstance(_physical, bool):
                    _physical = sum(
                        int(_v.get("calls") or 0)
                        for _v in (snapshot.get("rclone") or {}).values()
                        if isinstance(_v, dict)
                    )
                result["rcloneLogicalCalls"] = int(_physical or 0) + int(
                    result.get("rcloneCoalescedCalls") or 0
                )
                for _field in (
                    "pausedDurationSeconds",
                    "pauseRequestSeconds",
                    "pauseConfirmationWaitSeconds",
                    "lockWaitSeconds",
                    "lockHeldSeconds",
                    "lockedRevalidationSeconds",
                    "preparationSeconds",
                ):
                    result.setdefault(_field, 0.0)
                result.setdefault("pausedDurationComplete", True)
    except asyncio.CancelledError:
        # Best effort: never leave a stuck "active" indicator behind. The
        # callback is synchronous in production; an awaitable outcome is
        # closed rather than awaited while cancellation is in flight.
        if progress_callback is not None:
            try:
                outcome = progress_callback(
                    normalized_hash,
                    "failed",
                    reason="Traitement interrompu.",
                    code="interrupted",
                )
                if inspect.isawaitable(outcome):
                    outcome.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        raise
    assert result is not None
    result["totalDurationSeconds"] = round(time.monotonic() - started_mono, 3)
    result["organizationDurationSeconds"] = result["totalDurationSeconds"]
    if "detectionToSeedSeconds" not in result and isinstance(
        result.get("timeToSeedSeconds"), (int, float)
    ):
        # Fallback semantics: when no detection timestamp was available
        # (no processing record / no detection_mono), detection-to-seed
        # is approximated by wrapper-start-to-seed (timeToSeedSeconds).
        result["detectionToSeedSeconds"] = result["timeToSeedSeconds"]
    # Compact INFO synthesis (one line per torrent): the principal
    # durations/counts for immediate latency diagnosis. Per-call detail
    # stays at DEBUG in _refresh_one_dir.
    _rename_m = result.get("renameMetrics") if isinstance(result.get("renameMetrics"), dict) else {}
    _qbit_calls = 0
    for _entry in (result.get("qbitRequestCounts") or {}).values():
        if isinstance(_entry, dict):
            _qbit_calls += int(_entry.get("calls") or 0)
    logger.info(
        "auto-organize[%s]: phase=completed status=%s "
        "preparation_seconds=%s source_parent_seconds=%s source_child_seconds=%s "
        "rclone_wait_seconds=%s "
        "preparation_inventory_scan_seconds=%s preparation_metadata_seconds=%s "
        "preparation_metadata_cache=%s preparation_plan_build_seconds=%s "
        "revalidation_inventory_scan_seconds=%s revalidation_metadata_seconds=%s "
        "revalidation_metadata_cache=%s revalidation_plan_build_seconds=%s "
        "locked_revalidation_seconds=%s pause_seconds=%s "
        "rename_files=%s rename_folders=%s rename_posts_seconds=%s "
        "rename_wait_seconds=%s rename_polls=%s qbit_calls=%s rclone_calls=%s "
        "resume_seconds=%s refresh_seconds=%s time_to_seed_seconds=%s "
        "detection_to_seed_seconds=%s duration_seconds=%.3f",
        normalized_hash[:8],
        result.get("status") or "",
        result.get("preparationSeconds"),
        result.get("sourceParentSeconds"),
        result.get("sourceChildSeconds"),
        result.get("rcloneSemaphoreWaitSeconds"),
        result.get("preparationInventoryScanSeconds"),
        result.get("preparationMetadataPrewarmSeconds"),
        result.get("preparationMetadataCacheOutcome"),
        result.get("preparationPlanBuildSeconds"),
        result.get("revalidationInventoryScanSeconds"),
        result.get("revalidationMetadataPrewarmSeconds"),
        result.get("revalidationMetadataCacheOutcome"),
        result.get("revalidationPlanBuildSeconds"),
        result.get("lockedRevalidationSeconds"),
        result.get("pausedDurationSeconds") if result.get("pausedDurationSeconds") is not None else "unknown",
        _rename_m.get("fileOps"),
        _rename_m.get("folderOps"),
        _rename_m.get("postSeconds"),
        _rename_m.get("waitSeconds"),
        _rename_m.get("extraPolls"),
        _qbit_calls,
        result.get("rclonePhysicalCalls"),
        result.get("resumeDurationSeconds"),
        result.get("refreshDurationSeconds"),
        result.get("timeToSeedSeconds"),
        result.get("detectionToSeedSeconds"),
        result["totalDurationSeconds"],
    )
    # Close the record with the outcome stage. A successful organization is
    # a sub-step of the wider media workflow: the manager reopens the record
    # with the destination-refresh / Jellyfin stages that follow.
    terminal_by_status = {
        "organized": "completed",
        "already_organized": "completed",
        "skipped": "skipped",
        "failed": "failed",
        "partial_failure": "partial_failure",
    }
    terminal_stage = terminal_by_status.get(str(result.get("status") or ""))
    if terminal_stage:
        await _emit_progress(
            progress_callback,
            normalized_hash,
            terminal_stage,
            reason=str(result.get("reason") or ""),
            code=str(result.get("code") or ""),
        )
    return result
