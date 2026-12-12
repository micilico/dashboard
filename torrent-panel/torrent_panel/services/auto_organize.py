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
    _common_root,
    _is_complete,
    _normalized_paths,
    _normalize_qbit_root,
    _path_key,
    _torrents_fresh,
    apply_organization_plan,
    build_library_inventory,
    build_organization_plan,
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
    if not callable(getattr(qbit, "files", None)):
        return fallback
    try:
        payload = await qbit.files(torrent_hash)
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
) -> Exception | None:
    """Refresh one dir with the bounded retry policy; log every attempt."""
    last_error: Exception | None = None
    stage = progress_stage or _progress_stage_for_phase(phase)
    for attempt in range(1, _REFRESH_ATTEMPTS + 1):
        await _emit_progress(
            progress_callback, torrent_hash, stage, attempt=attempt, max_attempts=_REFRESH_ATTEMPTS
        )
        started = time.monotonic()
        try:
            await refresh_rclone(
                dirs=[directory],
                recursive=recursive,
                async_run=False,
                timeout_seconds=_REFRESH_TIMEOUT_SECONDS,
            )
            if attempt > 1:
                logger.info(
                    "auto-organize[%s]: %s refresh succeeded on attempt %d "
                    "kind=ok duration_seconds=%.3f dir=%s recursive=%s",
                    torrent_hash[:8],
                    phase,
                    attempt,
                    time.monotonic() - started,
                    directory,
                    recursive,
                )
            return None
        except Exception as exc:
            last_error = exc
            logger.warning(
                "auto-organize[%s]: %s refresh attempt %d/%d failed "
                "kind=%s duration_seconds=%.3f dir=%s recursive=%s error=%s",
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
            )
            if attempt < _REFRESH_ATTEMPTS:
                await asyncio.sleep(0.5 * attempt)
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
) -> Exception | None:
    """Refresh ancestors root-first (confirmed each), then the target dir.

    Stops at the first dir that keeps failing after its retries: deeper
    refreshes are pointless (and misleading) until ancestors are confirmed
    fresh. Never falls back to a recursive refresh of the whole library.
    """
    steps = [(ancestor, False) for ancestor in _ancestor_dirs(target_dir)]
    if include_target:
        steps.append((target_dir, target_recursive))
    for directory, recursive in steps:
        error = await _refresh_one_dir(
            refresh_rclone,
            directory,
            recursive,
            torrent_hash,
            phase,
            progress_callback=progress_callback,
            progress_stage=progress_stage,
        )
        if error is not None:
            return error
    return None


async def _wait_until_settled(
    qbit: Any,
    torrent_hash: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> tuple[dict[str, Any] | None, str]:
    """Wait for any in-flight recheck to finish. Returns (torrent, reason)."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last: dict[str, Any] | None = None
    while True:
        last = await _fetch_torrent(qbit, torrent_hash)
        if last is None:
            return None, "not_found"
        if _state(last) not in _CHECKING_STATES:
            return last, ""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return last, "checking_timeout"
        await asyncio.sleep(min(poll_seconds, remaining))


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
    while True:
        try:
            last = await _fetch_torrent(qbit, torrent_hash)
        except Exception:
            reason = "verification_unavailable"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last, reason
            await asyncio.sleep(min(poll_seconds, remaining))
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
        effective_poll = poll_seconds
        if require_recheck_cycle and not saw_checking:
            effective_poll = min(poll_seconds, 0.5)
        await asyncio.sleep(min(effective_poll, remaining))


async def _pause_and_verify(
    qbit: Any,
    torrent_hash: str,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> bool:
    """Pause the torrent, then verify the paused state is really effective.

    A pause request whose response is lost may still have been applied by
    qBittorrent, so the effective state is polled rather than trusting the
    call outcome. Returns True only when a paused/stopped state is observed.
    """
    with contextlib.suppress(Exception):
        await qbit.pause_many([torrent_hash])
    deadline = time.monotonic() + max(0.0, timeout_seconds)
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
        await asyncio.sleep(min(poll_seconds, remaining))


async def _resume_and_confirm_forced(
    qbit: Any,
    torrent_hash: str,
    *,
    expected_save_path: str,
    timeout_seconds: float,
    poll_seconds: float,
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
        while True:
            try:
                torrent = await _fetch_torrent(qbit, torrent_hash)
            except Exception:
                reason = "forced_sharing_verification_unavailable"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(poll_seconds, remaining))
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
            await asyncio.sleep(min(poll_seconds, remaining))
    paused = await _pause_and_verify(
        qbit, torrent_hash, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds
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
) -> dict[str, Any]:
    if not qbit_root or not mount_root:
        return _result(
            "skipped",
            "Racine qBittorrent ou montage média non configuré — rangement automatique refusé.",
            torrent_hash=torrent_hash,
            code="config_missing",
        )
    if refresh_rclone is None:
        return _result(
            "skipped",
            "Actualisation rclone indisponible — rangement automatique refusé.",
            torrent_hash=torrent_hash,
            code="rclone_refresh_unavailable",
        )

    fresh = await _fetch_torrent(qbit, torrent_hash)
    if fresh is None:
        return _result(
            "skipped",
            "Torrent introuvable — rangement automatique ignoré.",
            torrent_hash=torrent_hash,
            code="not_found",
        )
    name = str(fresh.get("name") or "Torrent")

    def skipped(reason: str, code: str, **extra: Any) -> dict[str, Any]:
        return _result(
            "skipped", reason, torrent_hash=torrent_hash, name=name, code=code, **extra
        )

    if _manual_stop(snapshot_torrent, fresh):
        return skipped(
            "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
            "manual_stop",
        )
    if _state(fresh) in _ABNORMAL_STATES:
        return skipped(
            f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
            "abnormal_state",
        )
    if _state(fresh) in _CHECKING_STATES:
        settled, reason = await _wait_until_settled(
            qbit,
            torrent_hash,
            timeout_seconds=verify_timeout_seconds,
            poll_seconds=verify_poll_seconds,
        )
        if settled is None:
            return skipped(
                "Torrent introuvable — rangement automatique ignoré.", "not_found"
            )
        if reason:
            return skipped(
                "Vérification qBittorrent toujours en cours — rangement automatique ignoré.",
                reason,
            )
        fresh = settled
        name = str(fresh.get("name") or name)
        if _manual_stop(snapshot_torrent, fresh):
            return skipped(
                "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
                "manual_stop",
            )
        if _state(fresh) in _ABNORMAL_STATES:
            return skipped(
                f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
                "abnormal_state",
            )
    if not _is_complete(fresh):
        return skipped(
            f"Torrent incomplet ({_state(fresh) or 'état inconnu'}) — rangement automatique ignoré.",
            "incomplete",
        )

    await _emit_progress(progress_callback, torrent_hash, "refreshing_source")
    source_dir, source_recursive = await _source_refresh_target(
        qbit, fresh, torrent_hash, qbit_root, mount_root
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
        return skipped(
            "Actualisation rclone du dossier source impossible — rangement automatique ignoré.",
            "rclone_refresh_failed",
            source_dirs=[source_dir],
        )

    # The refresh above took time: re-validate before building the plan.
    fresh = await _fetch_torrent(qbit, torrent_hash)
    if fresh is None:
        return skipped(
            "Torrent introuvable — rangement automatique ignoré.",
            "not_found",
            source_dirs=[source_dir],
        )
    name = str(fresh.get("name") or name)
    if _manual_stop(snapshot_torrent, fresh):
        return skipped(
            "Arrêt manuel pendant le délai de traitement — rangement automatique ignoré.",
            "manual_stop",
            source_dirs=[source_dir],
        )
    if _state(fresh) in _ABNORMAL_STATES:
        return skipped(
            f"État anormal ({_state(fresh)}) — rangement automatique ignoré.",
            "abnormal_state",
            source_dirs=[source_dir],
        )
    if _state(fresh) in _CHECKING_STATES or not _is_complete(fresh):
        return skipped(
            f"Torrent incomplet ou en vérification ({_state(fresh) or 'état inconnu'}) — rangement automatique ignoré.",
            "incomplete",
            source_dirs=[source_dir],
        )
    save_path_before_plan = _save_path(fresh)

    async def load_inventory() -> Any | None:
        try:
            if inventory_cache is not None:
                loaded = await inventory_cache.get(mount_root, qbit_root, force=True)
            else:
                loaded = await asyncio.to_thread(
                    build_library_inventory, mount_root, qbit_root
                )
        except Exception as exc:
            logger.warning(
                "auto-organize[%s]: inventory failed: %s",
                torrent_hash[:8],
                _sanitize_reason(str(exc)),
            )
            return None
        if loaded is None or not getattr(loaded, "available", False):
            return None
        return loaded

    async def build_plan(inventory_obj: Any) -> dict[str, Any]:
        return await build_organization_plan(
            qbit,
            qbit_root,
            hashes=[torrent_hash],
            mount_root=mount_root,
            metadata_resolver=metadata_resolver,
            inventory=inventory_obj,
        )

    await _emit_progress(progress_callback, torrent_hash, "inventory")
    inventory = await load_inventory()
    if inventory is None:
        return skipped(
            "Inventaire du montage indisponible — rangement automatique refusé.",
            "inventory_unavailable",
            source_dirs=[source_dir],
        )

    await _emit_progress(progress_callback, torrent_hash, "analyzing")
    try:
        plan = await build_plan(inventory)
    except QbitError as exc:
        return _result(
            "failed",
            exc.public_message,
            torrent_hash=torrent_hash,
            name=name,
            code="plan_failed",
            source_dirs=[source_dir],
        )

    # Bounded retry: files may still be invisible in the mount inventory
    # right after the refresh (stale VFS cache). Wait a few seconds, refresh
    # the ancestor chain again and force-rebuild the inventory once; if the
    # files are still missing the plan classification below skips as before.
    if any(
        str(item.get("hash") or "").lower() == torrent_hash
        for item in plan.get("missingTorrents", [])
    ):
        logger.warning(
            "auto-organize[%s]: files still missing from inventory after refresh; "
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
        )
        if retry_error is None:
            await _emit_progress(progress_callback, torrent_hash, "inventory")
            refreshed_inventory = await load_inventory()
            if refreshed_inventory is not None:
                await _emit_progress(progress_callback, torrent_hash, "analyzing")
                try:
                    plan = await build_plan(refreshed_inventory)
                    inventory = refreshed_inventory
                except QbitError as exc:
                    logger.warning(
                        "auto-organize[%s]: inventory retry plan failed, keeping first plan: %s",
                        torrent_hash[:8],
                        exc.public_message,
                    )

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
        return skipped(
            "Collision nécessitant un nettoyage — rangement automatique ignoré, aucune suppression effectuée.",
            "cleanup_required",
            source_dirs=[source_dir],
        )

    if already and not entries:
        entry = dict(already[0])
        moved = False
    elif entries:
        entry = dict(entries[0])
        moved = True
    else:
        code, reason = (
            _skip_reason_code(warnings_for_hash[0])
            if warnings_for_hash
            else (
                "unclassified",
                "Film, série, jeu ou livre non identifié",
            )
        )
        return skipped(reason, code, source_dirs=[source_dir])

    entry.pop("cleanup", None)
    target_path = str(entry.get("targetPath") or "")
    destination_dir = _mount_relative_dir(target_path, qbit_root, mount_root)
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

    def unconfirmed_reason(phase: str) -> str:
        # Only a torrent we actually moved was paused (apply confirms the
        # pause before mutating). For an already-organized torrent nothing
        # paused it on our behalf, so never claim a pause we did not verify.
        if moved:
            return f"{phase} — torrent laissé en pause, aucune reprise."
        return f"{phase} — aucune reprise forcée effectuée, état du torrent inchangé."

    # Inventory scan, manifest fetches and metadata resolution above can take
    # a while: re-read the torrent state right before applying anything. A
    # manual stop (or a location change) during plan construction must abort
    # the automatic path instead of mutating files under the user's pause.
    await _emit_progress(
        progress_callback,
        torrent_hash,
        "analyzing",
        destination_label=destination_label or None,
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
    if _save_path(latest) != save_path_before_plan:
        return skipped(
            "Emplacement du torrent modifié pendant l'analyse — rangement automatique ignoré.",
            "location_changed",
            source_dirs=[source_dir],
        )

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
        apply_result = await apply_organization_plan(
            _SetLocationProgressQbit(qbit, _on_set_location),
            filtered_plan,
            progress=_apply_progress,
            recheck=False,
        )
        if int(apply_result.get("organized") or 0) != 1 or int(
            apply_result.get("failed") or 0
        ):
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

    # No post-move rclone refresh here: the caller (media workflow) refreshes
    # the returned source + destination dirs right after this step, with its
    # own retries. Refreshing twice from here was a redundant third rc call.
    # For an already-organized torrent nothing paused it on our behalf, so a
    # manual stop observed during verification must still abort everything.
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
    )
    if verify_reason == "manual_stop":
        return skipped(
            "Arrêt manuel pendant la vérification — rangement automatique ignoré.",
            "manual_stop",
            source_dirs=[source_dir],
            destination_dirs=[destination_dir],
        )
    if verified is None or verify_reason:
        return _result(
            "failed",
            unconfirmed_reason("Déplacement non confirmé par qBittorrent"),
            code=f"move_not_confirmed:{verify_reason or 'unknown'}",
            **base_result,
        )

    if moved:
        # Discover the new destination and observe the source disappearance
        # through the same parent-first refresh: the destination's ancestors
        # are refreshed before it, and the source's ancestors are refreshed
        # so the stale source folder entry is evicted from its parent
        # listing. Failures are logged (per attempt) and propagated via
        # postRefreshOk=False so the media workflow performs its own
        # targeted refresh instead of assuming success from the move.
        base_result["moveConfirmed"] = True
        await _emit_progress(
            progress_callback,
            torrent_hash,
            "refreshing_destination",
            destination_label=destination_label or None,
        )
        dest_error = await _refresh_with_ancestors(
            refresh_rclone,
            destination_dir,
            True,
            torrent_hash,
            "post-move-destination",
            progress_callback=progress_callback,
            progress_stage="refreshing_destination",
        )
        if dest_error is not None:
            logger.warning(
                "auto-organize[%s]: post-move destination refresh failed; media workflow will retry",
                torrent_hash[:8],
            )
        source_error = await _refresh_with_ancestors(
            refresh_rclone,
            source_dir,
            source_recursive,
            torrent_hash,
            "post-move-source",
            include_target=False,
            progress_callback=progress_callback,
            progress_stage="refreshing_destination",
        )
        if source_error is not None:
            logger.warning(
                "auto-organize[%s]: post-move source-ancestors refresh failed; media workflow will retry",
                torrent_hash[:8],
            )
        base_result["postRefreshOk"] = dest_error is None and source_error is None
        first_post_error = dest_error or source_error
        if first_post_error is not None:
            base_result["postRefreshError"] = _sanitize_reason(
                first_post_error.public_message
                if isinstance(first_post_error, QbitError)
                else str(first_post_error)
            )
    else:
        # Already organized: the confirmed pre-plan refresh (ancestors +
        # target) is the refresh covering this torrent's current location.
        base_result["postRefreshOk"] = True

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
        )
        if verified is None or verify_reason:
            return _result(
                "failed",
                unconfirmed_reason("Revérification non confirmée par qBittorrent"),
                code=f"move_not_confirmed:{verify_reason or 'unknown'}",
                **base_result,
            )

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
    )
    if not forced:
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

    return _result(
        "already_organized" if not moved else "organized",
        "Torrent déjà rangé — partage forcé activé."
        if not moved
        else "Torrent rangé — partage forcé activé.",
        **base_result,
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
) -> dict[str, Any]:
    """Organize one just-completed torrent, then force its sharing.

    Always returns a result dict (errors are isolated per torrent and never
    propagate, except cancellation).
    """
    normalized_hash = str(torrent_hash or "").lower()
    lock_context = (
        organize_lock if organize_lock is not None else contextlib.nullcontext()
    )
    await _emit_progress(
        progress_callback,
        normalized_hash,
        "waiting_lock",
        name=str((snapshot_torrent or {}).get("name") or "") or None,
    )
    try:
        async with lock_context:
            result = await _organize_locked(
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
                inventory_retry_delay_seconds=max(0.0, inventory_retry_delay_seconds),
                progress_callback=progress_callback,
            )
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
    except Exception as exc:  # isolate: one torrent must never break the batch
        logger.exception("auto-organize[%s] crashed", normalized_hash[:8])
        detail = (
            exc.public_message
            if isinstance(exc, QbitError)
            else _sanitize_reason(str(exc))
        )
        await _emit_progress(
            progress_callback,
            normalized_hash,
            "failed",
            reason=detail,
            code="unexpected_error",
        )
        return _result(
            "failed",
            detail,
            torrent_hash=normalized_hash,
            name=str((snapshot_torrent or {}).get("name") or "Torrent"),
            code="unexpected_error",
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
