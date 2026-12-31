"""Direct HTTP link import with resumable remote chunks.

A public direct URL is probed (redirects followed, Range support checked),
then downloaded through the same remote-chunk transport as Gofile imports.
Only the original user URL is stored server-side (internal ``_url`` field) so
a failed transfer can be resumed; it is never exposed by the public API or
written to logs.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import posixpath
import re
import shutil
import socket
import time
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from .. import config
from ..security import resolve_path_within
from ..storage import invalidate_after_mutation
from . import media
from .downloads import DownloadRegistry, SpeedTracker, get_registry, utc_now
from .gofile import (
    USER_AGENT,
    GofileClient,
    GofileError,
    GofileFile,
    RcloneError,
    RcloneRemote,
    _RetryableRangeError,
    _format_bytes,
    _format_rate,
    _organize_summary,
    _parse_retry_after,
    _prune_empty_dirs,
    _refresh_remote_paths,
    _reserve_job_dir,
    _retry_delay,
    _safe_relative,
    sanitize_entry_name,
)

logger = logging.getLogger("cloud_panel.services.direct")

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 6


def _host_rejected(host: str) -> bool:
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized or normalized == "localhost" or normalized.endswith(".localhost") or normalized.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_direct_url(value: object) -> str:
    raw = str(value or "").strip()
    if not raw or len(raw) > 4096:
        raise GofileError(
            "direct_invalid_url",
            "Lien direct invalide.",
            "Coller une URL http(s) publique vers un fichier",
        )
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise GofileError(
            "direct_invalid_url",
            "Lien direct invalide.",
            "Coller une URL http(s) publique vers un fichier",
        ) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise GofileError(
            "direct_invalid_url",
            "Lien direct invalide.",
            "Coller une URL http(s) publique vers un fichier",
        )
    if parsed.username or parsed.password:
        raise GofileError(
            "direct_invalid_url",
            "Les identifiants dans l’URL ne sont pas autorisés.",
            "Coller une URL publique sans identifiants",
        )
    if _host_rejected(parsed.hostname):
        raise GofileError(
            "direct_invalid_url",
            "Cette adresse n’est pas autorisée.",
            "Utiliser une URL publique http(s)",
        )
    return raw


def _filename_from_disposition(value: str | None) -> str:
    if not value:
        return ""
    text = str(value)
    match = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;\r\n]+)", text, re.IGNORECASE)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    match = re.search(r'filename\s*=\s*"([^"\r\n]+)"', text, re.IGNORECASE)
    if match:
        return match.group(1)
    match = re.search(r"filename\s*=\s*([^;\r\n]+)", text, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return ""


class DirectHttpClient(GofileClient):
    """HTTP client adapter that lets direct URLs reuse the chunked engine."""

    def __init__(
        self,
        source_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._source_url = validate_direct_url(source_url)
        self._file_id = hashlib.sha256(self._source_url.encode("utf-8")).hexdigest()[:32]
        self._check_host = transport is None
        super().__init__(
            token="direct",
            transport=transport,
            timeout=timeout,
            sleep=sleep,
            service_name="Le serveur",
        )

    def _download_headers(self, item: GofileFile) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        }

    def _validate_network_url(self, value: str) -> str:
        try:
            parsed = urlsplit(value)
        except ValueError:
            parsed = None
        if (
            parsed is None
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or _host_rejected(parsed.hostname)
        ):
            raise GofileError(
                "direct_invalid_url",
                "Lien direct invalide ou non autorisé.",
                "Utiliser une URL publique http(s)",
            )
        if not self._check_host:
            return value
        try:
            host = parsed.hostname.strip().lower().rstrip(".")
            try:
                addresses = [ipaddress.ip_address(host)]
            except ValueError:
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                addresses = []
                for info in infos:
                    address = info[4][0]
                    try:
                        addresses.append(ipaddress.ip_address(address))
                    except ValueError:
                        continue
            if not addresses or any(
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
                or ip.is_unspecified
                for ip in addresses
            ):
                raise GofileError(
                    "direct_invalid_url",
                    "Cette adresse n’est pas autorisée.",
                    "Utiliser une URL publique http(s)",
                )
        except socket.gaierror:
            raise GofileError(
                "direct_unreachable",
                "Le serveur du lien direct est injoignable.",
                "Vérifier le lien puis réessayer",
            ) from None
        return value

    def _probe_once(self) -> GofileFile:
        current = self._source_url
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        for _ in range(_MAX_REDIRECTS + 1):
            current = self._validate_network_url(current)
            with self._client.stream(
                "GET",
                current,
                headers={**headers, "Range": "bytes=0-0"},
            ) as response:
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise GofileError(
                            "direct_invalid_url",
                            "Redirection invalide.",
                            "Vérifier le lien",
                        )
                    current = urljoin(current, location)
                    continue
                if status in _RETRYABLE_STATUSES:
                    raise _RetryableRangeError(
                        _parse_retry_after(response.headers.get("retry-after")),
                        status,
                    )
                if status == 416:
                    content_range = (response.headers.get("content-range") or "").lower()
                    match = re.search(r"/(\d+)\s*$", content_range)
                    if match and int(match.group(1)) == 0:
                        size = 0
                    else:
                        raise GofileError(
                            "direct_file_unavailable",
                            "Le fichier n’est pas téléchargeable pour le moment.",
                            "Vérifier le lien puis réessayer",
                        )
                elif status in {200, 206}:
                    content_type = (response.headers.get("content-type") or "").lower()
                    if content_type.startswith("text/html"):
                        raise GofileError(
                            "direct_file_unavailable",
                            "Le lien ne pointe pas vers un fichier téléchargeable.",
                            "Vérifier le lien",
                        )
                    size: int | None = None
                    if status == 206:
                        content_range = (response.headers.get("content-range") or "").lower()
                        match = re.search(r"bytes\s+\d+-\d+/(\d+)\s*$", content_range)
                        if match:
                            size = int(match.group(1))
                    if size is None:
                        raw_length = response.headers.get("content-length")
                        try:
                            size = int(raw_length) if raw_length is not None else None
                        except (TypeError, ValueError):
                            size = None
                    if size is None or size < 0:
                        raise GofileError(
                            "direct_file_unavailable",
                            "La taille du fichier est introuvable.",
                            "Veuillez vérifier le lien",
                        )
                else:
                    raise GofileError(
                        "direct_file_unavailable",
                        f"Le fichier n’est pas téléchargeable (HTTP {status}).",
                        "Vérifier le lien ou réessayer plus tard",
                    )
                filename = _filename_from_disposition(response.headers.get("content-disposition"))
                if not filename:
                    filename = unquote(urlsplit(current).path.rstrip("/").rsplit("/", 1)[-1])
                filename = sanitize_entry_name(filename or "fichier", "fichier")
                return GofileFile(
                    parts=(),
                    name=filename,
                    size=size,
                    link=current,
                    file_id=self._file_id,
                )
        raise GofileError(
            "direct_invalid_url",
            "Trop de redirections pour ce lien.",
            "Vérifier le lien",
        )

    def probe(self) -> GofileFile:
        attempt = 0
        max_attempts = config.GOFILE_RETRY_MAX_ATTEMPTS
        host = urlsplit(self._source_url).hostname or "direct"
        while True:
            try:
                return self._probe_once()
            except _RetryableRangeError as exc:
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "direct_probe_unavailable host=%s attempts=%d status=%s",
                        host,
                        attempt,
                        exc.status_code,
                    )
                    raise GofileError(
                        "download_unavailable",
                        f"Le serveur est temporairement indisponible (HTTP {exc.status_code}).",
                        "Réessayer plus tard",
                    ) from exc
                delay = _retry_delay(attempt, exc.retry_after)
                logger.warning(
                    "direct_probe_retry host=%s attempt=%d/%d status=%s delay=%.1fs",
                    host,
                    attempt,
                    max_attempts,
                    exc.status_code,
                    delay,
                )
                self._sleep(delay)
            except GofileError:
                raise
            except (httpx.HTTPError, OSError) as exc:
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "direct_probe_failed host=%s attempts=%d error=%s",
                        host,
                        attempt,
                        exc.__class__.__name__,
                    )
                    raise GofileError(
                        "download_failed",
                        "Impossible de contacter le serveur du lien direct.",
                        "Vérifier le lien puis réessayer",
                    ) from exc
                self._sleep(_retry_delay(attempt))

    def resolve(self, content_id: str | None = None, password: str | None = None) -> list[GofileFile]:
        del content_id, password
        return [self.probe()]


def _translate_direct_error(exc: BaseException) -> GofileError:
    if not isinstance(exc, GofileError):
        return GofileError(
            "download_failed",
            "Le téléchargement a échoué.",
            "Vérifier les journaux puis réessayer",
        )
    mapping = {
        "gofile_unavailable": (
            "download_unavailable",
            "Le serveur est temporairement indisponible.",
            "Réessayer plus tard",
        ),
        "gofile_file_unavailable": (
            "download_file_unavailable",
            "Le fichier n’est pas téléchargeable pour le moment.",
            "Vérifier le lien ou réessayer plus tard",
        ),
        "gofile_download_failed": (
            "download_failed",
            "Le téléchargement a échoué.",
            "Réessayer plus tard",
        ),
        "gofile_upload_failed": (
            "upload_failed",
            "Envoi du fichier vers la bibliothèque impossible.",
            "Réessayer plus tard ; vérifier l’espace et la connexion rclone",
        ),
        "gofile_range_unsupported": (
            "range_unsupported",
            "Le serveur ne prend pas en charge le téléchargement segmenté.",
            "Réessayer ; si cela persiste, désactiver CLOUD_PANEL_GOFILE_PARALLEL_STREAMS",
        ),
        "gofile_too_large": (
            "too_large",
            exc.message,
            exc.recovery,
        ),
    }
    code, message, recovery = mapping.get(exc.code, (exc.code, exc.message, exc.recovery))
    return GofileError(code, message, recovery)


def run_direct_import(
    context: object,
    *,
    url: str,
    client: DirectHttpClient | None = None,
    download_id: str | None = None,
    registry: DownloadRegistry | None = None,
) -> dict[str, Any]:
    """Job body: probe a direct URL, download resumable chunks, organize."""
    if config.GOFILE_UPLOAD_MODE != "rclone":
        raise GofileError(
            "direct_unconfigured",
            "Le téléchargement direct nécessite le mode rclone.",
            "Passer CLOUD_PANEL_GOFILE_UPLOAD_MODE à rclone puis redémarrer Cloud Panel",
        )
    source_url = validate_direct_url(url)
    active_registry = registry
    if active_registry is None and download_id:
        active_registry = get_registry()
    staging_root_rel = _safe_relative(config.GOFILE_STAGING_PATH, fallback="gofile")
    library_root = _safe_relative(config.GOFILE_LIBRARY_ROOT, fallback="") if config.GOFILE_LIBRARY_ROOT else ""
    parts_root_rel = _safe_relative(config.GOFILE_PARTS_PATH, fallback="gofile/.partial")
    tracker = SpeedTracker() if active_registry is not None and download_id else None

    def report(**kwargs: Any) -> None:
        reporter = getattr(context, "report", None)
        if callable(reporter):
            reporter(**kwargs)
        if active_registry is None or not download_id:
            return
        data = kwargs.get("data") if isinstance(kwargs.get("data"), dict) else {}
        phase = data.get("phase")
        speed = average = eta = None
        progress = kwargs.get("progress")
        total = kwargs.get("total")
        if phase == "organizing":
            progress = None
            total = None
        if phase == "downloading" and tracker is not None and progress is not None:
            speed, average, eta = tracker.update(int(progress or 0), total_bytes=total)
        elif phase in {"resolving", "assembling", "organizing"}:
            speed, average, eta = 0, 0, None
        active_registry.update_progress(
            download_id,
            message=kwargs.get("message"),
            progress=progress,
            total=total,
            data=data,
            speed=speed,
            average_speed=average,
            eta_seconds=eta,
        )

    def control_intent() -> str | None:
        if active_registry is not None and download_id:
            intent = active_registry.control_intent(download_id)
            if intent:
                return intent
        if bool(getattr(context, "cancelled", False)):
            return "cancel"
        return None

    def cancelled() -> bool:
        return control_intent() is not None

    own_client = client is None
    active_client = client or DirectHttpClient(source_url)
    uploader: RcloneRemote | None = None
    job_dir_rel: str | None = None
    job_dir_abs: str | None = None
    stage = "resolving"
    if active_registry is not None and download_id:
        active_registry.update(
            download_id,
            status="running",
            phase="resolving",
            message="Analyse du lien direct…",
            startedAt=utc_now(),
            finishedAt=None,
            error=None,
            speed=0,
            averageSpeed=0,
            etaSeconds=None,
            persist=True,
        )
    try:
        initial_intent = control_intent()
        if initial_intent == "pause":
            raise GofileError("download_paused", "Téléchargement mis en pause.", "Reprendre")
        if initial_intent == "cancel":
            raise GofileError("download_cancelled", "Téléchargement annulé.", "Relancer l'import")
        try:
            uploader = RcloneRemote()
        except RcloneError:
            raise GofileError(
                "direct_unconfigured",
                "L'envoi direct vers rclone n'est pas configuré.",
                "Renseigner CLOUD_PANEL_RCLONE_REMOTE (ex. ultracc:downloads) puis redémarrer Cloud Panel",
            ) from None
        report(
            message="Analyse du lien direct…",
            progress=0,
            total=None,
            data={"phase": "resolving"},
        )
        item = active_client.probe()
        if active_registry is not None and download_id:
            active_registry.update(
                download_id,
                label=item.name,
                fileCount=1,
                file=item.name,
                fileIndex=1,
                persist=True,
            )
        total_bytes = item.size
        logger.info(
            "direct_import_start files=1 total=%s name=%r",
            _format_bytes(total_bytes),
            item.name,
        )
        stored_staging = ""
        if active_registry is not None and download_id:
            stored_record = active_registry.get(download_id) or {}
            stored_staging = _safe_relative(
                str(stored_record.get("stagingPath") or ""),
                fallback="",
            )
        if stored_staging:
            job_dir_rel = stored_staging
            try:
                job_dir_abs = resolve_path_within(
                    config.MOUNT_PATH,
                    job_dir_rel,
                    must_exist=False,
                )
            except ValueError:
                stored_staging = ""
        if not stored_staging:
            base_name = f"direct-{download_id[:8]}" if download_id else f"direct-{item.file_id[:8]}"
            job_dir_rel, job_dir_abs = _reserve_job_dir(staging_root_rel, base_name)
        try:
            os.makedirs(job_dir_abs, exist_ok=True)
        except OSError:
            pass
        if active_registry is not None and download_id:
            active_registry.update(
                download_id,
                stagingPath=job_dir_rel,
                phase="downloading",
                message="Préparation du téléchargement…",
                persist=True,
            )
        stage = "downloading"
        done_bytes = 0
        started_at = time.monotonic()
        last_report = started_at
        last_log = started_at
        last_log_bytes = 0

        def emit_download(force: bool, *, file_bytes: int) -> None:
            nonlocal last_report, last_log, last_log_bytes
            now = time.monotonic()
            log_elapsed = now - last_log
            if log_elapsed >= config.GOFILE_LOG_INTERVAL_SECONDS:
                instant = (done_bytes - last_log_bytes) / log_elapsed
                average = done_bytes / max(now - started_at, 0.001)
                percent = (done_bytes / total_bytes * 100.0) if total_bytes > 0 else 0.0
                logger.info(
                    "direct_speed file=%r done=%s/%s (%.1f%%) speed=%s average=%s",
                    item.name,
                    _format_bytes(done_bytes),
                    _format_bytes(total_bytes),
                    percent,
                    _format_rate(instant),
                    _format_rate(average),
                )
                last_log = now
                last_log_bytes = done_bytes
            if not force and now - last_report < 0.25:
                return
            last_report = now
            report(
                message=f"Téléchargement de {item.name} (1/1)",
                progress=done_bytes,
                total=total_bytes or None,
                data={
                    "phase": "downloading",
                    "file": item.name,
                    "fileIndex": 1,
                    "fileCount": 1,
                    "fileBytes": file_bytes,
                    "doneBytes": done_bytes,
                    "totalBytes": total_bytes,
                },
            )

        if tracker is not None:
            tracker.reset(0)
        existing_remote = uploader.list_files(job_dir_rel, recursive=True)
        final_path = posixpath.join(job_dir_rel, item.name)
        tracker_file = [0]
        last_assembly_report = [0.0]
        emit_download(True, file_bytes=0)

        if existing_remote.get(item.name) == item.size:
            done_bytes += item.size
            tracker_file[0] = item.size
            if tracker is not None:
                tracker.reset(done_bytes)
            emit_download(True, file_bytes=tracker_file[0])
        else:
            def on_chunk(count: int) -> None:
                nonlocal done_bytes
                tracker_file[0] += count
                done_bytes += count
                if config.GOFILE_MAX_FILE_BYTES and tracker_file[0] > config.GOFILE_MAX_FILE_BYTES:
                    raise GofileError(
                        "gofile_too_large",
                        f"Le fichier « {item.name} » dépasse la taille maximale autorisée.",
                        "Augmenter CLOUD_PANEL_GOFILE_MAX_FILE_BYTES ou retirer la limite",
                    )
                emit_download(False, file_bytes=tracker_file[0])

            def on_existing(count: int) -> None:
                nonlocal done_bytes
                if count:
                    tracker_file[0] += count
                    done_bytes += count
                    if tracker is not None:
                        tracker.reset(done_bytes)
                emit_download(True, file_bytes=tracker_file[0])

            def on_phase(phase: str) -> None:
                if phase != "assembling":
                    return
                report(
                    message=f"Assemblage de {item.name}…",
                    progress=done_bytes,
                    total=total_bytes or None,
                    data={
                        "phase": "assembling",
                        "file": item.name,
                        "fileIndex": 1,
                        "fileCount": 1,
                        "fileBytes": item.size,
                        "doneBytes": done_bytes,
                        "totalBytes": total_bytes,
                    },
                )

            def on_assembled(copied: int) -> None:
                now = time.monotonic()
                if now - last_assembly_report[0] < 0.25:
                    return
                last_assembly_report[0] = now
                report(
                    message=f"Assemblage de {item.name}…",
                    progress=done_bytes,
                    total=total_bytes or None,
                    data={
                        "phase": "assembling",
                        "file": item.name,
                        "fileIndex": 1,
                        "fileCount": 1,
                        "fileBytes": item.size,
                        "assembledBytes": copied,
                        "doneBytes": done_bytes,
                        "totalBytes": total_bytes,
                    },
                )

            parts_relative = posixpath.join(
                parts_root_rel,
                str(download_id or item.file_id),
                item.file_id[:16],
            )
            active_client.download_remote_chunked(
                item,
                posixpath.join(job_dir_rel, item.name),
                uploader=uploader,
                parts_relative=parts_relative,
                on_chunk=on_chunk,
                on_existing=on_existing,
                on_phase=on_phase,
                on_assembled=on_assembled,
                cancelled=cancelled,
                content_id="direct",
                password=None,
            )
        if uploader is not None and download_id:
            uploader.purge_quietly(posixpath.join(parts_root_rel, str(download_id)))
        _refresh_remote_paths([job_dir_rel], recursive=True)

        stage = "organizing"
        outcome = "review"
        reason: str | None = None
        organize_result: dict[str, Any] | None = None
        plan_summary: dict[str, Any] | None = None
        message = ""

        def on_organize_progress(event: dict[str, object]) -> None:
            raw_total = event.get("total")
            total = int(raw_total) if isinstance(raw_total, int) and raw_total > 0 else None
            raw_completed = event.get("completed")
            completed = int(raw_completed) if isinstance(raw_completed, int) else 0
            report(
                message=str(event.get("message") or "Rangement en cours")[:500],
                progress=max(0, completed),
                total=total,
                data={
                    "phase": "organizing",
                    "category": str(event.get("category") or "")[:40],
                    "name": str(event.get("name") or "")[:200],
                    "status": str(event.get("status") or "")[:20],
                    "processed": int(event.get("processed") or 0),
                    "failed": int(event.get("failed") or 0),
                },
            )

        if config.GOFILE_AUTO_ORGANIZE:
            report(
                message="Rangement des contenus…",
                progress=0,
                total=None,
                data={"phase": "organizing"},
            )
            plan = media.build_organization_plan(job_dir_rel, library_root=library_root)
            plan_summary = plan.get("totals")
            if plan.get("status") == "ready":
                organize_result = media.apply_organization_plan(
                    job_dir_rel,
                    on_progress=on_organize_progress,
                    library_root=library_root,
                )
                if organize_result.get("failed_items") or organize_result.get("errors"):
                    outcome, reason = "review", "partial"
                    message = (
                        "Rangement partiel : certains éléments restent dans "
                        f"« {job_dir_rel} » et demandent une vérification."
                    )
                else:
                    outcome, reason = "organized", None
                    message = "Contenu téléchargé et rangé dans la bibliothèque."
            elif plan.get("status") == "conflict":
                outcome, reason = "review", "conflict"
                message = (
                    "Fichiers téléchargés dans « "
                    f"{job_dir_rel} » mais rangement impossible : un conflit a été détecté."
                )
            else:
                outcome, reason = "review", "empty"
                message = (
                    "Fichiers téléchargés dans « "
                    f"{job_dir_rel} » mais aucun média reconnu à ranger."
                )
        else:
            outcome, reason = "review", "disabled"
            message = f"Fichiers téléchargés dans « {job_dir_rel} » (rangement automatique désactivé)."

        refresh_paths: list[str] = [job_dir_rel]
        if library_root:
            refresh_paths.extend(
                posixpath.join(library_root, name) for name in ("Films", "Series", "Jeux", "Livres")
            )
        try:
            invalidate_after_mutation(*refresh_paths)
            _refresh_remote_paths([job_dir_rel], recursive=True)
            if outcome == "organized":
                _prune_empty_dirs(job_dir_abs, os.path.dirname(job_dir_abs))
        except Exception:  # pragma: no cover - refresh is best effort
            logger.info("direct post-import refresh failed", exc_info=True)

        result = {
            "outcome": outcome,
            "reason": reason,
            "contentId": "",
            "stagingPath": job_dir_rel if outcome == "review" else "",
            "files": 1,
            "bytes": total_bytes,
            "totals": plan_summary,
            "organized": _organize_summary(organize_result) if organize_result else None,
            "message": message,
        }
        logger.info(
            "direct_import_done outcome=%s bytes=%d",
            outcome,
            total_bytes,
        )
        report(message=message)
        if active_registry is not None and download_id:
            active_registry.update(
                download_id,
                status="completed",
                phase="completed",
                progress=total_bytes,
                total=total_bytes,
                speed=0,
                averageSpeed=0,
                etaSeconds=None,
                stagingPath=result["stagingPath"],
                outcome=outcome,
                reason=reason or "",
                message=message,
                error=None,
                finishedAt=utc_now(),
                persist=True,
            )
            active_registry.clear_controls(download_id)
        return result
    except Exception as exc:
        intent = control_intent()
        if active_registry is not None and download_id:
            if intent == "pause":
                active_registry.update(
                    download_id,
                    status="paused",
                    phase="downloading",
                    speed=0,
                    averageSpeed=0,
                    etaSeconds=None,
                    message="Téléchargement mis en pause.",
                    error=None,
                    finishedAt=utc_now(),
                    persist=True,
                )
                active_registry.clear_controls(download_id)
                raise GofileError(
                    "download_paused",
                    "Téléchargement mis en pause.",
                    "Reprendre le téléchargement",
                ) from exc
            if intent == "cancel":
                if uploader is not None and job_dir_rel:
                    uploader.purge_quietly(job_dir_rel)
                if uploader is not None and download_id:
                    uploader.purge_quietly(posixpath.join(parts_root_rel, str(download_id)))
                if job_dir_abs:
                    shutil.rmtree(job_dir_abs, ignore_errors=True)
                active_registry.mark_cancelled(download_id)
                active_registry.clear_controls(download_id)
                raise GofileError(
                    "download_cancelled",
                    "Téléchargement annulé.",
                    "Relancer l'import",
                ) from exc
            public_error = _translate_direct_error(exc)
            if not isinstance(exc, GofileError):
                logger.exception("direct import failed")
            active_registry.update(
                download_id,
                status="failed",
                speed=0,
                averageSpeed=0,
                etaSeconds=None,
                message=public_error.message,
                error=public_error.public_error,
                finishedAt=utc_now(),
                persist=True,
            )
            active_registry.clear_controls(download_id)
            raise public_error from exc
        if not isinstance(exc, GofileError):
            logger.exception("direct import failed")
        raise
    finally:
        if own_client:
            active_client.close()
