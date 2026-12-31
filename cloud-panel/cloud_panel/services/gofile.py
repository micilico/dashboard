"""Gofile link import.

A gofile.io share link is resolved through the public Gofile API, downloaded
into a staging folder, then handed to the media organizer. The organizer
targets the same library folders as Torrent Panel, so imported content is
sorted exactly like the rest of the library. Anything the organizer cannot
classify safely (conflict, unknown media) stays in staging for review.

Bytes reach the staging folder either through the rclone FUSE mount (``mount``
mode, VFS-cached on the VPS disk until the file is closed) or straight to the
remote with ``rclone rcat`` (``rclone`` mode: streaming, no local copy, suited
to very large files).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import posixpath
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, BinaryIO, Callable
from urllib.parse import quote, urlsplit

import httpx

from .. import config, rclone_refresh
from ..security import resolve_path_within
from ..storage import invalidate_after_mutation
from . import media
from .downloads import DownloadRegistry, SpeedTracker, get_registry, utc_now

logger = logging.getLogger("cloud_panel.services.gofile")

# Sent as both User-Agent and as the language/platform pair baked into the
# website token: Gofile recomputes the hash server-side from these headers.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_LANGUAGE = "en-US"
_WEB_ORIGIN = "https://gofile.io"
_CONTENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_UNSAFE_NAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_MAX_NAME_LENGTH = 180
_MAX_DEPTH = 20
_ORGANIZE_EXPORT_KEYS = (
    "success",
    "series_count",
    "series_moved",
    "movies_moved",
    "games_moved",
    "books_moved",
    "duplicates_skipped",
    "duplicates_signaled",
    "requested_items",
    "completed_items",
    "failed_items",
)


# Guest accounts are rate-limited, so reuse one across imports instead of
# creating a throwaway account for every pasted link.
_guest_token_lock = threading.Lock()
_guest_token_cache = {"token": ""}


def _invalidate_guest_token() -> None:
    with _guest_token_lock:
        _guest_token_cache["token"] = ""


class GofileError(Exception):
    """User-facing import failure with a stable public error envelope."""

    def __init__(self, code: str, message: str, recovery: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recovery = recovery

    @property
    def public_error(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "recovery": self.recovery}


_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_LINK_EXPIRED_STATUSES = frozenset({401, 403, 404, 410})
_MAX_LINK_REFRESHES = 5
_RETRYABLE_REFRESH_ERRORS = frozenset(
    {
        "gofile_rate_limited",
        "gofile_unavailable",
        "gofile_unreachable",
        "gofile_token_invalid",
    }
)


class _RetryableRangeError(Exception):
    """Transient Gofile answer (429/5xx) while fetching one Range block."""

    def __init__(self, retry_after: float | None = None, status_code: int | None = None) -> None:
        super().__init__("retryable Gofile status")
        self.retry_after = retry_after
        self.status_code = status_code


def _parse_retry_after(value: str | None) -> float | None:
    """Parse Retry-After as delay-seconds or an HTTP-date."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = (moment - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


def _retry_delay(attempt: int, retry_after: float | None = None) -> float:
    """Capped exponential backoff, honoring Retry-After when it is longer."""
    base = config.GOFILE_RETRY_BACKOFF_SECONDS
    cap = config.GOFILE_RETRY_MAX_BACKOFF_SECONDS
    if base <= 0.0 or cap <= 0.0:
        delay = 0.0
    else:
        exponent = max(0, min(int(attempt) - 1, 30))
        delay = min(cap, base * (2.0**exponent))
    if retry_after is not None:
        capped = min(max(0.0, retry_after), config.GOFILE_RETRY_AFTER_MAX_SECONDS)
        delay = max(delay, capped)
    return delay


class _RetryCoordinator:
    """Shared cooldown so a 429/5xx pauses every parallel worker at once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until = 0.0

    def postpone(self, delay: float) -> float:
        now = time.monotonic()
        until = now + max(0.0, float(delay))
        with self._lock:
            if until > self._until:
                self._until = until
            return max(0.0, self._until - now)

    def remaining(self) -> float:
        with self._lock:
            return max(0.0, self._until - time.monotonic())


class RcloneError(Exception):
    """Internal rclone subprocess failure (translated to a public GofileError)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _raise_if_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise GofileError(
            "gofile_cancelled",
            "Téléchargement annulé.",
            "Relancer l'import",
        )


class _RcatWriter:
    """stdin pipe of one ``rclone rcat`` streaming upload process."""

    def __init__(self, process: subprocess.Popen[bytes], stderr: BinaryIO) -> None:
        self._process = process
        self._stderr = stderr
        self._closed = False

    def _stderr_tail(self) -> str:
        try:
            self._stderr.seek(0)
            raw = self._stderr.read() or b""
        except (OSError, ValueError):
            return ""
        lines = [line.strip() for line in raw.decode("utf-8", "replace").splitlines() if line.strip()]
        return lines[-1][:200] if lines else ""

    def _close_stderr(self) -> None:
        try:
            self._stderr.close()
        except OSError:
            pass

    def _kill(self) -> None:
        if self._process.poll() is not None:
            return
        try:
            self._process.terminate()
            self._process.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self._process.kill()
                self._process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def write(self, chunk: bytes) -> None:
        stream = self._process.stdin
        if stream is None:
            raise RcloneError("rclone_rcat", "stdin unavailable")
        try:
            stream.write(chunk)
        except (BrokenPipeError, OSError, ValueError) as exc:
            detail = self._stderr_tail() or exc.__class__.__name__
            raise RcloneError("rclone_rcat", detail) from exc

    def finish(self, *, cancelled: Callable[[], bool] | None = None) -> None:
        """Close stdin, wait for rclone to flush the remaining SFTP chunks."""
        self._closed = True
        stream = self._process.stdin
        if stream is not None:
            try:
                stream.close()
            except (BrokenPipeError, OSError, ValueError):
                pass
        deadline = time.monotonic() + config.RCLONE_FINISH_TIMEOUT_SECONDS
        while True:
            try:
                code = self._process.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if cancelled is not None and cancelled():
                    self._kill()
                    self._close_stderr()
                    raise GofileError(
                        "gofile_cancelled",
                        "Téléchargement annulé.",
                        "Relancer l'import",
                    ) from None
                if time.monotonic() >= deadline:
                    self._kill()
                    self._close_stderr()
                    raise RcloneError("rclone_rcat_timeout", "flush timeout") from None
        detail = self._stderr_tail() if code != 0 else ""
        self._close_stderr()
        if code != 0:
            raise RcloneError("rclone_rcat", f"exit={code} {detail}".strip())

    def abort(self) -> None:
        """Stop the upload and discard its stderr buffer (best effort)."""
        self._closed = True
        stream = self._process.stdin
        if stream is not None:
            try:
                stream.close()
            except (BrokenPipeError, OSError, ValueError):
                pass
        self._kill()
        self._close_stderr()


class RcloneRemote:
    """Stream uploads straight to the rclone remote, bypassing the FUSE mount.

    The mount caches every file opened for writing in its VFS cache (on the
    VPS disk) and only starts uploading once the file is closed. ``rclone
    rcat`` instead streams stdin to the backend with backpressure, so a
    hundred-gigabyte import never touches the VPS disk.
    """

    def __init__(self, remote_prefix: str | None = None) -> None:
        prefix = (config.RCLONE_REMOTE if remote_prefix is None else remote_prefix).strip().rstrip("/")
        if not prefix or ":" not in prefix:
            raise RcloneError("gofile_upload_unconfigured", "remote prefix missing")
        self._prefix = prefix

    def path(self, relative: str) -> str:
        clean = _safe_relative(relative, fallback="")
        if not clean:
            raise RcloneError("gofile_upload_path", "invalid relative path")
        return f"{self._prefix}/{clean}"

    @staticmethod
    def _base_args(subcommand: str) -> list[str]:
        args = [config.RCLONE_BIN, subcommand]
        if config.RCLONE_CONFIG:
            args += ["--config", config.RCLONE_CONFIG]
        if config.RCLONE_CACHE_DIR:
            args += ["--cache-dir", config.RCLONE_CACHE_DIR]
        return args

    def _run(self, subcommand: str, *args: str, timeout: float | None = None) -> None:
        command = [*self._base_args(subcommand), *args]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout or config.RCLONE_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RcloneError(f"rclone_{subcommand}", exc.__class__.__name__) from exc
        if completed.returncode != 0:
            lines = [
                line.strip()
                for line in (completed.stderr or b"").decode("utf-8", "replace").splitlines()
                if line.strip()
            ]
            detail = lines[-1][:200] if lines else f"exit={completed.returncode}"
            missing_delete = subcommand == "deletefile" and (
                "object not found" in detail
                or "doesn't exist" in detail
                or "directory not found" in detail
            )
            if not missing_delete:
                logger.warning("rclone %s failed (%s)", subcommand, detail)
            raise RcloneError(f"rclone_{subcommand}", detail)

    def move(self, source: str, destination: str) -> None:
        self._run("moveto", source, destination)

    def delete_quietly(self, target: str) -> None:
        try:
            self._run("deletefile", target)
        except RcloneError:
            pass

    def purge_quietly(self, relative: str) -> None:
        try:
            target = self.path(relative)
        except RcloneError:
            return
        try:
            self._run("purge", target, timeout=max(config.RCLONE_CONTROL_TIMEOUT_SECONDS, 120.0))
        except RcloneError:
            pass

    def list_files(self, relative: str, *, recursive: bool = False) -> dict[str, int]:
        """Return ``{relative_path: size}`` for committed remote objects."""
        try:
            target = self.path(relative)
        except RcloneError:
            return {}
        command = [*self._base_args("lsjson"), "--files-only"]
        if recursive:
            command.append("--recursive")
        command.append(target)
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=config.RCLONE_CONTROL_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if completed.returncode != 0:
            # A missing directory is an empty checkpoint, not a fatal error.
            return {}
        try:
            entries = json.loads((completed.stdout or b"[]").decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return {}
        if not isinstance(entries, list):
            return {}
        result: dict[str, int] = {}
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("IsDir"):
                continue
            if "Size" not in entry:
                continue
            try:
                size = int(entry.get("Size"))
            except (TypeError, ValueError):
                continue
            raw_path = entry.get("Path")
            if not isinstance(raw_path, str) or not raw_path:
                raw_path = str(entry.get("Name") or "")
            normalized = raw_path.replace("\\", "/").strip("/")
            if normalized:
                result[normalized] = max(0, size)
        return result

    def cat_file(self, relative: str):
        """Yield bytes of one remote file through a dedicated ``rclone cat``."""
        target = self.path(relative)
        command = [*self._base_args("cat"), "--log-level", "ERROR", target]
        stderr = tempfile.TemporaryFile()
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        except OSError as exc:
            stderr.close()
            raise RcloneError("rclone_cat", exc.__class__.__name__) from exc

        def stderr_tail() -> str:
            try:
                stderr.seek(0)
                raw = stderr.read() or b""
            except (OSError, ValueError):
                return ""
            lines = [
                line.strip()
                for line in raw.decode("utf-8", "replace").splitlines()
                if line.strip()
            ]
            return lines[-1][:200] if lines else ""

        finished = False
        try:
            stream = process.stdout
            if stream is None:
                raise RcloneError("rclone_cat", "stdout unavailable")
            while True:
                chunk = stream.read(max(1, config.GOFILE_CHUNK_SIZE))
                if not chunk:
                    break
                yield chunk
            code = process.wait()
            finished = True
            if code != 0:
                raise RcloneError("rclone_cat", f"exit={code} {stderr_tail()}".strip())
        finally:
            if not finished and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        process.kill()
                        process.wait(timeout=2.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            try:
                stderr.close()
            except OSError:
                pass

    def start_upload(self, target: str) -> _RcatWriter:
        command = [*self._base_args("rcat"), "--log-level", "ERROR"]
        if config.RCLONE_SFTP_CHUNK_SIZE:
            command += ["--sftp-chunk-size", config.RCLONE_SFTP_CHUNK_SIZE]
        if config.RCLONE_SFTP_CONCURRENCY > 0:
            command += ["--sftp-concurrency", str(config.RCLONE_SFTP_CONCURRENCY)]
        command.append(target)
        # stderr goes to an unlinked temp file: a chatty rclone can never block
        # on a full pipe, and nothing is left behind on disk after the upload.
        stderr = tempfile.TemporaryFile()
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )
        except OSError as exc:
            stderr.close()
            raise RcloneError("rclone_rcat", exc.__class__.__name__) from exc
        return _RcatWriter(process, stderr)


@dataclass(slots=True)
class GofileFile:
    parts: tuple[str, ...]
    name: str
    size: int
    link: str
    file_id: str

    @property
    def relative_path(self) -> str:
        return "/".join((*self.parts, self.name))


def parse_gofile_url(value: str) -> str:
    """Return the Gofile content id (share code or UUID) of a gofile.io link."""
    raw = (value or "").strip()
    if not raw or len(raw) > 512:
        raise GofileError(
            "gofile_invalid_url",
            "Lien Gofile invalide.",
            "Coller un lien https://gofile.io/d/…",
        )
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise GofileError(
            "gofile_invalid_url",
            "Lien Gofile invalide.",
            "Coller un lien https://gofile.io/d/…",
        ) from None
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme != "https"
        or host not in {"gofile.io", "www.gofile.io"}
        or len(parts) != 2
        or parts[0] not in {"d", "download"}
        or not _CONTENT_ID_RE.fullmatch(parts[1])
    ):
        raise GofileError(
            "gofile_invalid_url",
            "Lien Gofile invalide.",
            "Coller un lien https://gofile.io/d/…",
        )
    return parts[1]


def website_token(
    account_token: str,
    user_agent: str,
    *,
    language: str = _LANGUAGE,
    secret: str | None = None,
    now: float | None = None,
) -> str:
    """Reproduce gofile.io/js/wt.obf.js (globalThis.generateWT)."""
    active_secret = config.GOFILE_WT_SECRET if secret is None else secret
    slot = int((time.time() if now is None else now) // 14400)
    payload = f"{user_agent}::{language}::{account_token}::{slot}::{active_secret}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sanitize_entry_name(value: str, fallback: str = "fichier") -> str:
    name = _UNSAFE_NAME_RE.sub("_", str(value or "")).strip().rstrip(". ")
    if name in {"", ".", ".."}:
        name = fallback
    if len(name) > _MAX_NAME_LENGTH:
        stem, ext = os.path.splitext(name)
        ext = ext[:20]
        name = stem[: _MAX_NAME_LENGTH - len(ext)] + ext
    return name


def _unique_name(used: set[str], name: str) -> str:
    candidate = name
    stem, ext = os.path.splitext(name)
    suffix = 2
    while candidate.casefold() in used:
        candidate = f"{stem} ({suffix}){ext}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _safe_relative(value: str, *, fallback: str) -> str:
    raw = (value or "").strip().strip("/")
    if not raw:
        return fallback
    normalized = posixpath.normpath(raw)
    parts = normalized.split("/")
    if (
        normalized in {".", ".."}
        or normalized.startswith("/")
        or "\\" in normalized
        or any(part in {"", ".", ".."} for part in parts)
    ):
        return fallback
    return normalized


def _ensure_download_url(link: str) -> None:
    try:
        parsed = urlsplit(link)
    except ValueError:
        parsed = None
    host = (parsed.hostname or "").lower() if parsed else ""
    if parsed is None or parsed.scheme != "https" or not (host == "gofile.io" or host.endswith(".gofile.io")):
        raise GofileError(
            "gofile_bad_link",
            "Lien de téléchargement Gofile inattendu.",
            "Réessayer ; si cela persiste, vérifier le lien",
        )


def _as_size(value: object) -> int:
    try:
        return max(0, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


class GofileClient:
    """Minimal Gofile API client (guest or configured account)."""

    def __init__(
        self,
        *,
        token: str = "",
        user_agent: str = USER_AGENT,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
        api_base: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        service_name: str = "Gofile",
    ) -> None:
        self._token = token or ""
        self._cached_token = ""
        self._service_name = str(service_name or "Gofile")
        self._user_agent = user_agent
        self._sleep = sleep
        self._api_base = (api_base or config.GOFILE_API_BASE).rstrip("/")
        effective_timeout = config.GOFILE_TIMEOUT_SECONDS if timeout is None else timeout
        self._client = httpx.Client(
            timeout=httpx.Timeout(effective_timeout, connect=min(10.0, effective_timeout)),
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GofileClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _base_headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._user_agent,
            "Origin": _WEB_ORIGIN,
            "Referer": _WEB_ORIGIN + "/",
            "Accept": "*/*",
        }

    def _signed_headers(self, token: str) -> dict[str, str]:
        headers = {
            "X-Website-Token": website_token(token, self._user_agent),
            "X-BL": _LANGUAGE,
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _raise_for_status(payload: dict[str, Any]) -> None:
        status = payload.get("status")
        if status == "ok":
            return
        if status in {"error-notFound", "error-contentNotFound", "error-noSuchContent"}:
            raise GofileError(
                "gofile_not_found",
                "Lien Gofile introuvable ou supprimé.",
                "Vérifier le lien",
            )
        if status in {"error-rateLimit", "error-tooManyRequests"}:
            raise GofileError(
                "gofile_rate_limited",
                "Gofile limite les requêtes pour le moment.",
                "Réessayer dans quelques minutes",
            )
        if status in {"error-password", "error-wrongPassword", "error-passwordRequired"}:
            raise GofileError(
                "gofile_wrong_password",
                "Mot de passe Gofile incorrect.",
                "Vérifier le mot de passe du lien",
            )
        if status == "error-notPremium":
            raise GofileError(
                "gofile_rejected",
                "Gofile a refusé la requête (jeton du site expiré ou compte insuffisant).",
                "Réessayer plus tard ; si cela persiste, renseigner CLOUD_PANEL_GOFILE_TOKEN ou CLOUD_PANEL_GOFILE_WT_SECRET",
            )
        if status in {"error-token", "error-wrongToken", "error-accountId"}:
            raise GofileError(
                "gofile_token_invalid",
                "Session Gofile invalide.",
                "Réessayer",
            )
        raise GofileError(
            "gofile_api_error",
            "Gofile a renvoyé une erreur.",
            "Réessayer plus tard",
        )

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        token: str = "",
        params: dict[str, str] | None = None,
        retries: int = 2,
    ) -> dict[str, Any]:
        url = f"{self._api_base}{path}"
        headers = {**self._base_headers(), **self._signed_headers(token)}
        last_error: GofileError | None = None
        for attempt in range(retries + 1):
            if attempt:
                self._sleep(0.5 * (2 ** (attempt - 1)))
            try:
                response = self._client.request(method, url, headers=headers, params=params)
            except httpx.HTTPError:
                last_error = GofileError(
                    "gofile_unreachable",
                    "Gofile est injoignable.",
                    "Réessayer dans quelques minutes",
                )
                continue
            if response.status_code == 429:
                last_error = GofileError(
                    "gofile_rate_limited",
                    "Gofile limite les requêtes pour le moment.",
                    "Réessayer dans quelques minutes",
                )
                continue
            if response.status_code >= 500:
                last_error = GofileError(
                    "gofile_unavailable",
                    "Gofile est temporairement indisponible.",
                    "Réessayer dans quelques minutes",
                )
                continue
            try:
                payload = response.json()
            except ValueError:
                raise GofileError(
                    "gofile_bad_response",
                    "Réponse inattendue de Gofile.",
                    "Réessayer plus tard",
                ) from None
            if not isinstance(payload, dict):
                raise GofileError(
                    "gofile_bad_response",
                    "Réponse inattendue de Gofile.",
                    "Réessayer plus tard",
                )
            return payload
        raise last_error or GofileError(
            "gofile_unreachable",
            "Gofile est injoignable.",
            "Réessayer dans quelques minutes",
        )

    def account_token(self) -> str:
        if self._token:
            return self._token
        if self._cached_token:
            return self._cached_token
        with _guest_token_lock:
            if _guest_token_cache["token"]:
                self._cached_token = _guest_token_cache["token"]
                return self._cached_token
            payload = self._request_json("POST", "/accounts")
            self._raise_for_status(payload)
            data = payload.get("data")
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token:
                raise GofileError(
                    "gofile_bad_response",
                    "Réponse inattendue de Gofile.",
                    "Réessayer plus tard",
                )
            _guest_token_cache["token"] = token
            self._cached_token = token
            return token

    @staticmethod
    def _checked_data(payload: dict[str, Any], password_given: bool) -> dict[str, Any]:
        GofileClient._raise_for_status(payload)
        data = payload.get("data")
        if not isinstance(data, dict) or not data:
            raise GofileError(
                "gofile_not_found",
                "Lien Gofile introuvable ou supprimé.",
                "Vérifier le lien",
            )
        protected = data.get("canAccess") is False or bool(
            data.get("passwordStatus") and data.get("passwordStatus") != "passwordOk"
        )
        if protected:
            if password_given:
                raise GofileError(
                    "gofile_wrong_password",
                    "Mot de passe Gofile incorrect.",
                    "Vérifier le mot de passe du lien",
                )
            raise GofileError(
                "gofile_password_required",
                "Ce lien Gofile est protégé par un mot de passe.",
                "Renseigner le mot de passe du lien",
            )
        return data

    def _get_contents(
        self,
        content_id: str,
        *,
        token: str,
        password_hash: str | None,
    ) -> dict[str, Any]:
        def fetch(page: int) -> dict[str, Any]:
            params = {
                "cache": "true",
                "sortField": "createTime",
                "sortDirection": "1",
                "page": str(page),
                "pageSize": "1000",
            }
            if password_hash:
                params["password"] = password_hash
            payload = self._request_json(
                "GET",
                f"/contents/{quote(content_id, safe='')}",
                token=token,
                params=params,
            )
            GofileClient._raise_for_status(payload)
            data = payload.get("data")
            if not isinstance(data, dict) or not data:
                raise GofileError(
                    "gofile_not_found",
                    "Lien Gofile introuvable ou supprimé.",
                    "Vérifier le lien",
                )
            return payload

        first = fetch(1)
        data = first["data"]
        metadata = first.get("metadata") if isinstance(first.get("metadata"), dict) else {}
        try:
            total_pages = int(metadata.get("totalPages") or 1)
        except (TypeError, ValueError):
            total_pages = 1
        total_pages = max(1, min(total_pages, 1000))
        if total_pages > 1 and isinstance(data.get("children"), dict):
            children = dict(data["children"])
            for page in range(2, total_pages + 1):
                try:
                    extra = fetch(page)["data"]
                except GofileError:
                    break
                extra_children = extra.get("children")
                if not isinstance(extra_children, dict):
                    break
                children.update(extra_children)
            data["children"] = children
        return data

    def resolve(self, content_id: str, password: str | None = None) -> list[GofileFile]:
        password_hash = (
            hashlib.sha256(password.encode("utf-8")).hexdigest() if password else None
        )
        token = self.account_token()
        try:
            contents = self._get_contents(content_id, token=token, password_hash=password_hash)
        except GofileError as exc:
            if exc.code != "gofile_token_invalid" or self._token:
                raise
            # A cached guest account can be rotated server-side: retry once
            # with a fresh one.
            _invalidate_guest_token()
            self._cached_token = ""
            token = self.account_token()
            contents = self._get_contents(content_id, token=token, password_hash=password_hash)
        data = self._checked_data({"status": "ok", "data": contents}, bool(password))
        files: list[GofileFile] = []
        if data.get("type") == "file":
            self._append_file(files, (), data, set())
            return files
        self._walk(
            data,
            (),
            files,
            token=token,
            password_hash=password_hash,
            password_given=bool(password),
            depth=0,
        )
        return files

    @staticmethod
    def _append_file(
        files: list[GofileFile],
        parts: tuple[str, ...],
        raw: dict[str, Any],
        used_names: set[str],
    ) -> None:
        name = _unique_name(used_names, sanitize_entry_name(str(raw.get("name") or ""), "fichier"))
        link = raw.get("link")
        if not isinstance(link, str) or not link:
            raise GofileError(
                "gofile_file_unavailable",
                f"Le fichier « {name} » n'est pas téléchargeable pour le moment.",
                "Réessayer plus tard",
            )
        files.append(
            GofileFile(
                parts=parts,
                name=name,
                size=_as_size(raw.get("size")),
                link=link,
                file_id=str(raw.get("id") or ""),
            )
        )

    def _walk(
        self,
        data: dict[str, Any],
        parts: tuple[str, ...],
        files: list[GofileFile],
        *,
        token: str,
        password_hash: str | None,
        password_given: bool,
        depth: int,
    ) -> None:
        if depth > _MAX_DEPTH:
            raise GofileError(
                "gofile_too_deep",
                "Arborescence Gofile trop profonde.",
                "Réessayer avec un lien vers un sous-dossier",
            )
        raw_children = data.get("children")
        if isinstance(raw_children, dict):
            children = list(raw_children.values())
        elif isinstance(raw_children, list):
            children = raw_children
        else:
            children = []
        children = [child for child in children if isinstance(child, dict)]
        children.sort(key=lambda child: (str(child.get("name") or "").casefold(), str(child.get("id") or "")))
        used_names: set[str] = set()
        for child in children:
            kind = child.get("type")
            if kind == "folder":
                folder_name = _unique_name(
                    used_names, sanitize_entry_name(str(child.get("name") or ""), "dossier")
                )
                child_id = str(child.get("id") or "")
                if not child_id:
                    continue
                sub_data = self._checked_data(
                    {"status": "ok", "data": self._get_contents(child_id, token=token, password_hash=password_hash)},
                    password_given,
                )
                self._walk(
                    sub_data,
                    (*parts, folder_name),
                    files,
                    token=token,
                    password_hash=password_hash,
                    password_given=password_given,
                    depth=depth + 1,
                )
            elif kind == "file":
                self._append_file(files, parts, child, used_names)

    def _download_headers(self, item: GofileFile) -> dict[str, str]:
        _ensure_download_url(item.link)
        token = self.account_token()
        return {**self._base_headers(), "Cookie": f"accountToken={token}"}

    @staticmethod
    def _check_download_response(response: httpx.Response, item: GofileFile) -> None:
        if response.status_code != 200:
            if response.status_code in _RETRYABLE_STATUSES:
                raise _RetryableRangeError(
                    _parse_retry_after(response.headers.get("retry-after")),
                    response.status_code,
                )
            raise GofileError(
                "gofile_file_unavailable",
                f"Le fichier « {item.name} » n'est pas téléchargeable pour le moment.",
                "Réessayer plus tard",
            )
        content_type = response.headers.get("content-type", "").lower()
        if content_type.startswith("text/html"):
            raise GofileError(
                "gofile_file_unavailable",
                f"Le lien de téléchargement de « {item.name} » a expiré.",
                "Réessayer",
            )

    @staticmethod
    def _match_refreshed_file(item: GofileFile, files: list[GofileFile]) -> GofileFile | None:
        if item.file_id:
            for candidate in files:
                if candidate.file_id == item.file_id and candidate.size == item.size:
                    return candidate
        for candidate in files:
            if candidate.relative_path == item.relative_path and candidate.size == item.size:
                return candidate
        return None

    def download(
        self,
        item: GofileFile,
        destination: str,
        *,
        on_chunk: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Stream one file to ``destination`` through a ``.part`` temp file.

        This is the mount transport: bytes land in the mount's VFS cache and
        rclone only uploads once the file is closed. Prefer ``download_remote``
        when the VPS disk cannot hold the whole file.
        """
        headers = self._download_headers(item)
        temporary = f"{destination}.part"
        attempt = 0
        max_attempts = config.GOFILE_RETRY_MAX_ATTEMPTS

        while True:
            _raise_if_cancelled(cancelled)
            try:
                with self._client.stream("GET", item.link, headers=headers) as response:
                    self._check_download_response(response, item)
                    with open(temporary, "wb") as handle:
                        for chunk in response.iter_raw(max(1, config.GOFILE_CHUNK_SIZE)):
                            if not chunk:
                                continue
                            _raise_if_cancelled(cancelled)
                            handle.write(chunk)
                            if on_chunk is not None:
                                on_chunk(len(chunk))
                os.replace(temporary, destination)
                return
            except _RetryableRangeError as exc:
                _remove_quietly(temporary)
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "gofile download unavailable after %d attempts (status=%s)",
                        attempt,
                        exc.status_code,
                    )
                    raise GofileError(
                        "gofile_unavailable",
                        f"{self._service_name} est temporairement indisponible.",
                        "Réessayer plus tard",
                    ) from exc
                delay = _retry_delay(attempt, exc.retry_after)
                logger.warning(
                    "gofile_download_retry file=%r attempt=%d/%d status=%s delay=%.1fs",
                    item.name,
                    attempt,
                    max_attempts,
                    exc.status_code,
                    delay,
                )
                self._sleep(delay)
            except GofileError:
                _remove_quietly(temporary)
                raise
            except (httpx.HTTPError, OSError) as exc:
                _remove_quietly(temporary)
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning("gofile download failed (%s)", exc.__class__.__name__)
                    raise GofileError(
                        "gofile_download_failed",
                        f"Téléchargement de « {item.name} » impossible.",
                        "Réessayer plus tard",
                    ) from exc
                self._sleep(_retry_delay(attempt))

    def _supports_range(self, item: GofileFile, headers: dict[str, str]) -> bool:
        """Probe (without reading a body) whether the link honours Range.

        A transient 429/5xx is retried instead of permanently degrading the
        import to a single non-resumable stream. ``False`` is only returned
        when Gofile explicitly ignores Range (200) or answers another
        non-retryable status.
        """
        probe_headers = {**headers, "Range": "bytes=0-0"}
        attempt = 0
        max_attempts = config.GOFILE_RETRY_MAX_ATTEMPTS
        while True:
            try:
                with self._client.stream("GET", item.link, headers=probe_headers) as response:
                    if response.status_code == 206:
                        content_range = (response.headers.get("content-range") or "").lower()
                        supported = content_range.startswith("bytes 0-0/")
                        if not supported:
                            logger.info(
                                "gofile_range_probe_ignored file=%r status=206 content_range=%r",
                                item.name,
                                content_range[:80],
                            )
                        return supported
                    if response.status_code in _RETRYABLE_STATUSES:
                        raise _RetryableRangeError(
                            _parse_retry_after(response.headers.get("retry-after")),
                            response.status_code,
                        )
                    if response.status_code != 200:
                        logger.info(
                            "gofile_range_probe_status file=%r status=%d",
                            item.name,
                            response.status_code,
                        )
                    return False
            except _RetryableRangeError as exc:
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "gofile_range_probe_unavailable file=%r attempts=%d status=%s",
                        item.name,
                        attempt,
                        exc.status_code,
                    )
                    raise GofileError(
                        "gofile_unavailable",
                        f"{self._service_name} est temporairement indisponible.",
                        "Réessayer plus tard",
                    ) from exc
                delay = _retry_delay(attempt, exc.retry_after)
                logger.warning(
                    "gofile_range_probe_retry file=%r attempt=%d/%d status=%s delay=%.1fs",
                    item.name,
                    attempt,
                    max_attempts,
                    exc.status_code,
                    delay,
                )
                self._sleep(delay)
            except httpx.HTTPError as exc:
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "gofile_range_probe_failed file=%r attempts=%d error=%s",
                        item.name,
                        attempt,
                        exc.__class__.__name__,
                    )
                    raise GofileError(
                        "gofile_download_failed",
                        f"Téléchargement de « {item.name} » impossible.",
                        "Réessayer plus tard",
                    ) from exc
                self._sleep(_retry_delay(attempt))

    @staticmethod
    def _parallel_plan(item: GofileFile) -> tuple[int, int, int] | None:
        """Return (streams, block size, window) when parallel makes sense."""
        streams = config.GOFILE_PARALLEL_STREAMS
        if streams <= 1 or item.size < config.GOFILE_PARALLEL_MIN_BYTES:
            return None
        block_size = config.GOFILE_PARALLEL_CHUNK_SIZE
        blocks = max(1, (item.size + block_size - 1) // block_size)
        usable = min(streams, blocks)
        if usable <= 1:
            return None
        window = max(usable, min(config.GOFILE_PARALLEL_QUEUE_CHUNKS, blocks))
        return usable, block_size, window

    def _ranged_download(
        self,
        item: GofileFile,
        writer: _RcatWriter,
        *,
        streams: int,
        block_size: int,
        window: int,
        on_chunk: Callable[[int], None] | None,
        cancelled: Callable[[], bool] | None,
        current_request: Callable[[], tuple[str, dict[str, str], int]],
        refresh_download: Callable[[int], bool],
        range_start: int = 0,
        range_end: int | None = None,
    ) -> None:
        """Fetch fixed-size blocks in parallel and write them in order.

        Workers claim the next block index, fetch its Range into memory and
        publish it; the consumer writes blocks 0, 1, 2... to the rclone stdin.
        At most ``window`` claimed-but-unwritten blocks plus one in-progress
        block per worker stay in memory, and the window semaphore pauses the
        readers when the upload is slower than the downloads.

        ``range_start``/``range_end`` select a byte window of the file (used
        by the resumable remote-chunk transport); the default is the whole file.

        Transient answers (429/5xx, network cuts) retry with capped exponential
        backoff up to ``GOFILE_RETRY_MAX_ATTEMPTS``, honoring Retry-After. A
        429/5xx sets a shared cooldown so every worker pauses before retrying.
        """
        total = item.size
        window_start = max(0, min(total, int(range_start)))
        window_end = total if range_end is None else max(window_start, min(total, int(range_end)))
        span = window_end - window_start
        block_count = (span + block_size - 1) // block_size if span > 0 else 0
        stop = threading.Event()
        cond = threading.Condition()
        ready: dict[int, bytes] = {}
        errors: list[BaseException] = []
        claims = {"next": 0}
        slots = threading.Semaphore(window)
        coordinator = _RetryCoordinator()

        def stopped() -> bool:
            return stop.is_set() or (cancelled is not None and cancelled())

        def backoff(seconds: float) -> bool:
            """Interruptible retry pause; False when stopping/cancelling."""
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if stopped():
                    return False
                time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
            return not stopped()

        def wait_cooldown() -> bool:
            while True:
                remaining = coordinator.remaining()
                if remaining <= 0.0:
                    return True
                if not backoff(remaining):
                    return False

        def fetch_block(start: int, end: int) -> bytes | None:
            buffer = bytearray()
            offset = start
            attempt = 0
            max_attempts = config.GOFILE_RETRY_MAX_ATTEMPTS
            while offset < end:
                if stopped():
                    return None
                if not wait_cooldown():
                    return None
                link, headers, generation = current_request()
                range_headers = {**headers, "Range": f"bytes={offset}-{end - 1}"}
                try:
                    with self._client.stream("GET", link, headers=range_headers) as response:
                        if response.status_code == 200:
                            raise GofileError(
                                "gofile_range_unsupported",
                                f"{self._service_name} a ignoré le téléchargement segmenté.",
                                "Réessayer ; si cela persiste, désactiver CLOUD_PANEL_GOFILE_PARALLEL_STREAMS",
                            )
                        if response.status_code != 206:
                            if response.status_code in _RETRYABLE_STATUSES:
                                raise _RetryableRangeError(
                                    _parse_retry_after(response.headers.get("retry-after")),
                                    response.status_code,
                                )
                            if (
                                response.status_code in _LINK_EXPIRED_STATUSES
                                and refresh_download(generation)
                            ):
                                attempt += 1
                                if attempt >= max_attempts:
                                    raise GofileError(
                                        "gofile_file_unavailable",
                                        f"Le lien de téléchargement de « {item.name} » a expiré.",
                                        "Réessayer",
                                    )
                                continue
                            raise GofileError(
                                "gofile_file_unavailable",
                                f"Le fichier « {item.name} » n'est pas téléchargeable pour le moment.",
                                "Réessayer plus tard",
                            )
                        content_type = response.headers.get("content-type", "").lower()
                        if content_type.startswith("text/html"):
                            if refresh_download(generation):
                                attempt += 1
                                if attempt >= max_attempts:
                                    raise GofileError(
                                        "gofile_file_unavailable",
                                        f"Le lien de téléchargement de « {item.name} » a expiré.",
                                        "Réessayer",
                                    )
                                continue
                            raise GofileError(
                                "gofile_file_unavailable",
                                f"Le lien de téléchargement de « {item.name} » a expiré.",
                                "Réessayer",
                            )
                        for chunk in response.iter_raw(max(1, config.GOFILE_CHUNK_SIZE)):
                            if not chunk:
                                continue
                            if stopped():
                                return None
                            remaining = end - offset
                            if len(chunk) > remaining:
                                chunk = chunk[:remaining]
                            buffer += chunk
                            offset += len(chunk)
                            attempt = 0
                            if offset >= end:
                                break
                    if offset < end:
                        # Short read: resume from the first missing byte.
                        attempt += 1
                        if attempt >= max_attempts:
                            raise GofileError(
                                "gofile_download_failed",
                                f"Téléchargement de « {item.name} » impossible.",
                                "Réessayer plus tard",
                            )
                        if not backoff(_retry_delay(attempt)):
                            return None
                except _RetryableRangeError as exc:
                    attempt += 1
                    if attempt >= max_attempts:
                        logger.warning(
                            "gofile_range_unavailable file=%r attempts=%d status=%s",
                            item.name,
                            attempt,
                            exc.status_code,
                        )
                        raise GofileError(
                            "gofile_unavailable",
                            f"{self._service_name} est temporairement indisponible.",
                            "Réessayer plus tard",
                        ) from None
                    delay = _retry_delay(attempt, exc.retry_after)
                    logger.warning(
                        "gofile_range_retry file=%r block=%d-%d attempt=%d/%d status=%s delay=%.1fs",
                        item.name,
                        start,
                        end,
                        attempt,
                        max_attempts,
                        exc.status_code,
                        delay,
                    )
                    coordinator.postpone(delay)
                    if not backoff(delay):
                        return None
                except GofileError:
                    raise
                except (httpx.HTTPError, OSError) as exc:
                    attempt += 1
                    if attempt >= max_attempts:
                        raise GofileError(
                            "gofile_download_failed",
                            f"Téléchargement de « {item.name} » impossible.",
                            "Réessayer plus tard",
                        ) from exc
                    if not backoff(_retry_delay(attempt)):
                        return None
            return bytes(buffer)

        def worker() -> None:
            try:
                while True:
                    if not slots.acquire(timeout=0.25):
                        if stopped():
                            return
                        continue
                    if stopped():
                        slots.release()
                        return
                    with cond:
                        index = claims["next"]
                        if index >= block_count:
                            slots.release()
                            return
                        claims["next"] = index + 1
                    start = window_start + index * block_size
                    end = min(window_end, start + block_size)
                    try:
                        data = fetch_block(start, end)
                    except BaseException:
                        slots.release()
                        raise
                    if data is None or len(data) != end - start:
                        slots.release()
                        if data is not None:
                            with cond:
                                errors.append(
                                    GofileError(
                                        "gofile_download_failed",
                                        f"Téléchargement de « {item.name} » impossible.",
                                        "Réessayer plus tard",
                                    )
                                )
                                cond.notify_all()
                        return
                    with cond:
                        ready[index] = data
                        cond.notify_all()
            except BaseException as exc:  # noqa: BLE001 - forwarded to the consumer
                with cond:
                    errors.append(exc)
                    cond.notify_all()

        threads = [
            threading.Thread(target=worker, name=f"gofile-range-{index}", daemon=True)
            for index in range(streams)
        ]
        for thread in threads:
            thread.start()
        try:
            for index in range(block_count):
                with cond:
                    while index not in ready and not errors and not stopped():
                        _raise_if_cancelled(cancelled)
                        cond.wait(timeout=0.25)
                    if index not in ready:
                        if errors:
                            raise errors[0]
                        _raise_if_cancelled(cancelled)
                        if all(not thread.is_alive() for thread in threads):
                            raise GofileError(
                                "gofile_download_failed",
                                f"Téléchargement de « {item.name} » impossible.",
                                "Réessayer plus tard",
                            )
                        continue
                    data = ready.pop(index)
                writer.write(data)
                if on_chunk is not None:
                    on_chunk(len(data))
                slots.release()
        finally:
            stop.set()
            with cond:
                cond.notify_all()
            # Unblock workers waiting for a window slot.
            for _ in range(window + streams):
                slots.release()
            for thread in threads:
                thread.join(timeout=2.0)

    def download_remote(
        self,
        item: GofileFile,
        remote_relative: str,
        *,
        uploader: RcloneRemote,
        on_chunk: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        content_id: str | None = None,
        password: str | None = None,
    ) -> None:
        """Stream one file straight to the remote through ``rclone rcat``.

        The remote temp path (``<final>.part``) is renamed with ``rclone
        moveto`` once rclone has accepted every byte; any failure or
        cancellation deletes it so a partial upload never reaches the library.
        Large files served with HTTP Range support are fetched over several
        parallel connections (see ``_ranged_download``) to lift the single
        Gofile stream ceiling. When ``content_id`` is given, an expired CDN
        link is refreshed by re-resolving the share instead of aborting.
        """
        headers = self._download_headers(item)
        final = uploader.path(remote_relative)
        temporary = f"{final}.part"
        parallel = self._parallel_plan(item)
        if parallel is not None and not self._supports_range(item, headers):
            logger.info("gofile_parallel_disabled file=%r reason=range_unsupported", item.name)
            parallel = None
        elif parallel is not None:
            logger.info(
                "gofile_parallel file=%r streams=%d block=%s window=%d",
                item.name,
                parallel[0],
                _format_bytes(parallel[1]),
                parallel[2],
            )
        state_lock = threading.Lock()
        refresh_lock = threading.Lock()
        state = {
            "link": item.link,
            "headers": headers,
            "generation": 0,
            "refreshes": 0,
            "failed_generation": -1,
        }

        def current_request() -> tuple[str, dict[str, str], int]:
            with state_lock:
                return state["link"], state["headers"], state["generation"]

        def refresh_download(expected_generation: int) -> bool:
            if not content_id:
                return False
            with refresh_lock:
                with state_lock:
                    if state["generation"] > expected_generation:
                        return True
                    if state["failed_generation"] == expected_generation:
                        return False
                    if state["refreshes"] >= _MAX_LINK_REFRESHES:
                        return False
                try:
                    files = self.resolve(content_id, password=password or None)
                except GofileError as exc:
                    if exc.code in _RETRYABLE_REFRESH_ERRORS:
                        raise _RetryableRangeError(None) from exc
                    raise
                refreshed = self._match_refreshed_file(item, files)
                if refreshed is None:
                    with state_lock:
                        state["failed_generation"] = expected_generation
                    return False
                try:
                    new_headers = self._download_headers(refreshed)
                except GofileError as exc:
                    if exc.code in _RETRYABLE_REFRESH_ERRORS:
                        raise _RetryableRangeError(None) from exc
                    raise
                with state_lock:
                    if state["generation"] == expected_generation:
                        state["link"] = refreshed.link
                        state["headers"] = new_headers
                        state["generation"] += 1
                        state["refreshes"] += 1
                return True

        max_attempts = config.GOFILE_RETRY_MAX_ATTEMPTS
        if parallel is not None:
            streams, block_size, window = parallel
            writer: _RcatWriter | None = None
            try:
                _raise_if_cancelled(cancelled)
                writer = uploader.start_upload(temporary)
                self._ranged_download(
                    item,
                    writer,
                    streams=streams,
                    block_size=block_size,
                    window=window,
                    on_chunk=on_chunk,
                    cancelled=cancelled,
                    current_request=current_request,
                    refresh_download=refresh_download,
                )
                writer.finish(cancelled=cancelled)
                writer = None
                uploader.move(temporary, final)
                return
            except GofileError:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                raise
            except RcloneError as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                logger.warning("gofile remote upload failed (%s)", exc.code)
                raise GofileError(
                    "gofile_upload_failed",
                    f"Envoi de « {item.name} » vers la bibliothèque impossible.",
                    "Réessayer plus tard ; vérifier l'espace et la connexion rclone",
                ) from exc

        attempt = 0
        while True:
            _raise_if_cancelled(cancelled)
            link, current_headers, generation = current_request()
            writer = None
            try:
                with self._client.stream("GET", link, headers=current_headers) as response:
                    self._check_download_response(response, item)
                    writer = uploader.start_upload(temporary)
                    for chunk in response.iter_raw(max(1, config.GOFILE_CHUNK_SIZE)):
                        if not chunk:
                            continue
                        _raise_if_cancelled(cancelled)
                        # Blocks when rclone is slower than Gofile: natural
                        # backpressure, progress still counts accepted bytes.
                        writer.write(chunk)
                        if on_chunk is not None:
                            on_chunk(len(chunk))
                writer.finish(cancelled=cancelled)
                writer = None
                uploader.move(temporary, final)
                return
            except _RetryableRangeError as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning(
                        "gofile download unavailable after %d attempts (status=%s)",
                        attempt,
                        exc.status_code,
                    )
                    raise GofileError(
                        "gofile_unavailable",
                        f"{self._service_name} est temporairement indisponible.",
                        "Réessayer plus tard",
                    ) from exc
                delay = _retry_delay(attempt, exc.retry_after)
                logger.warning(
                    "gofile_download_retry file=%r attempt=%d/%d status=%s delay=%.1fs",
                    item.name,
                    attempt,
                    max_attempts,
                    exc.status_code,
                    delay,
                )
                self._sleep(delay)
            except GofileError as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                if exc.code == "gofile_file_unavailable":
                    try:
                        refreshed = refresh_download(generation)
                    except _RetryableRangeError as retry_exc:
                        attempt += 1
                        if attempt >= max_attempts:
                            raise GofileError(
                                "gofile_unavailable",
                                f"{self._service_name} est temporairement indisponible.",
                                "Réessayer plus tard",
                            ) from retry_exc
                        self._sleep(_retry_delay(attempt, retry_exc.retry_after))
                        continue
                    if refreshed:
                        attempt += 1
                        if attempt >= max_attempts:
                            raise
                        continue
                raise
            except RcloneError as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                logger.warning("gofile remote upload failed (%s)", exc.code)
                raise GofileError(
                    "gofile_upload_failed",
                    f"Envoi de « {item.name} » vers la bibliothèque impossible.",
                    "Réessayer plus tard ; vérifier l'espace et la connexion rclone",
                ) from exc
            except (httpx.HTTPError, OSError) as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(temporary)
                attempt += 1
                if attempt >= max_attempts:
                    logger.warning("gofile download failed (%s)", exc.__class__.__name__)
                    raise GofileError(
                        "gofile_download_failed",
                        f"Téléchargement de « {item.name} » impossible.",
                        "Réessayer plus tard",
                    ) from exc
                self._sleep(_retry_delay(attempt))

    def download_remote_chunked(
        self,
        item: GofileFile,
        remote_relative: str,
        *,
        uploader: RcloneRemote,
        parts_relative: str,
        on_chunk: Callable[[int], None] | None = None,
        on_existing: Callable[[int], None] | None = None,
        on_phase: Callable[[str], None] | None = None,
        on_assembled: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        content_id: str | None = None,
        password: str | None = None,
    ) -> None:
        """Download one Gofile file as resumable remote chunks, then assemble it.

        Each completed chunk is committed on the remote as a separate object
        (``<parts_relative>/chunk-NNNNNN``) before the next chunk starts.
        Failures keep committed chunks; a later call lists the remote folder
        and downloads only missing chunks before streaming them in order into
        the final file through ``rclone rcat``.
        """
        headers = self._download_headers(item)
        if not self._supports_range(item, headers):
            logger.info("gofile_chunked_range_unsupported file=%r", item.name)
            self.download_remote(
                item,
                remote_relative,
                uploader=uploader,
                on_chunk=on_chunk,
                cancelled=cancelled,
                content_id=content_id,
                password=password,
            )
            return

        base = _safe_relative(parts_relative, fallback="")
        if not base:
            raise RcloneError("gofile_upload_path", "invalid parts path")
        chunk_bytes = max(1, int(config.GOFILE_REMOTE_CHUNK_BYTES))
        chunk_count = (
            (item.size + chunk_bytes - 1) // chunk_bytes if item.size > 0 else 0
        )

        def chunk_name(index: int) -> str:
            return f"chunk-{index:06d}"

        def chunk_size(index: int) -> int:
            return min(chunk_bytes, item.size - index * chunk_bytes)

        remote_files = uploader.list_files(base, recursive=False)
        committed_bytes = 0
        missing: list[int] = []
        expected_names = {chunk_name(index) for index in range(chunk_count)}
        for index in range(chunk_count):
            name = chunk_name(index)
            expected = chunk_size(index)
            actual = remote_files.get(name)
            if actual == expected:
                committed_bytes += expected
            else:
                if actual is not None:
                    uploader.delete_quietly(uploader.path(posixpath.join(base, name)))
                missing.append(index)
        for name in remote_files:
            if name in expected_names:
                continue
            if name.endswith(".part") or name.startswith("chunk-"):
                uploader.delete_quietly(uploader.path(posixpath.join(base, name)))
        if on_existing is not None:
            on_existing(committed_bytes)

        state_lock = threading.Lock()
        refresh_lock = threading.Lock()
        state = {
            "link": item.link,
            "headers": self._download_headers(item),
            "generation": 0,
            "refreshes": 0,
            "failed_generation": -1,
        }

        def current_request() -> tuple[str, dict[str, str], int]:
            with state_lock:
                return state["link"], state["headers"], state["generation"]

        def refresh_download(expected_generation: int) -> bool:
            if not content_id:
                return False
            with refresh_lock:
                with state_lock:
                    if state["generation"] > expected_generation:
                        return True
                    if state["failed_generation"] == expected_generation:
                        return False
                    if state["refreshes"] >= _MAX_LINK_REFRESHES:
                        return False
                try:
                    files = self.resolve(content_id, password=password or None)
                except GofileError as exc:
                    if exc.code in _RETRYABLE_REFRESH_ERRORS:
                        raise _RetryableRangeError(None) from exc
                    raise
                refreshed = self._match_refreshed_file(item, files)
                if refreshed is None:
                    with state_lock:
                        state["failed_generation"] = expected_generation
                    return False
                try:
                    new_headers = self._download_headers(refreshed)
                except GofileError as exc:
                    if exc.code in _RETRYABLE_REFRESH_ERRORS:
                        raise _RetryableRangeError(None) from exc
                    raise
                with state_lock:
                    if state["generation"] == expected_generation:
                        state["link"] = refreshed.link
                        state["headers"] = new_headers
                        state["generation"] += 1
                        state["refreshes"] += 1
                return True

        streams = max(1, min(8, int(config.GOFILE_PARALLEL_STREAMS)))
        block_size = max(256 * 1024, int(config.GOFILE_PARALLEL_CHUNK_SIZE))
        max_window = max(1, min(64, int(config.GOFILE_PARALLEL_QUEUE_CHUNKS)))

        for index in missing:
            _raise_if_cancelled(cancelled)
            name = chunk_name(index)
            start = index * chunk_bytes
            end = min(item.size, start + chunk_bytes)
            span = end - start
            blocks = max(1, (span + block_size - 1) // block_size) if span > 0 else 0
            usable_streams = min(streams, max(1, blocks))
            window = max(usable_streams, min(max_window, max(1, blocks)))
            part_rel = posixpath.join(base, f"{name}.part")
            final_rel = posixpath.join(base, name)
            writer: _RcatWriter | None = None
            try:
                writer = uploader.start_upload(uploader.path(part_rel))
                if span > 0:
                    self._ranged_download(
                        item,
                        writer,
                        streams=usable_streams,
                        block_size=block_size,
                        window=window,
                        on_chunk=on_chunk,
                        cancelled=cancelled,
                        current_request=current_request,
                        refresh_download=refresh_download,
                        range_start=start,
                        range_end=end,
                    )
                writer.finish(cancelled=cancelled)
                writer = None
                uploader.move(uploader.path(part_rel), uploader.path(final_rel))
            except GofileError:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(uploader.path(part_rel))
                raise
            except RcloneError as exc:
                if writer is not None:
                    writer.abort()
                uploader.delete_quietly(uploader.path(part_rel))
                logger.warning("gofile remote chunk upload failed (%s)", exc.code)
                raise GofileError(
                    "gofile_upload_failed",
                    f"Envoi de « {item.name} » vers la bibliothèque impossible.",
                    "Réessayer plus tard ; vérifier l'espace et la connexion rclone",
                ) from exc

        if on_phase is not None:
            on_phase("assembling")
        final_path = uploader.path(remote_relative)
        final_part = f"{final_path}.part"
        writer = None
        assembled = 0
        try:
            _raise_if_cancelled(cancelled)
            writer = uploader.start_upload(final_part)
            for index in range(chunk_count):
                _raise_if_cancelled(cancelled)
                chunk_rel = posixpath.join(base, chunk_name(index))
                stream = uploader.cat_file(chunk_rel)
                try:
                    for data in stream:
                        _raise_if_cancelled(cancelled)
                        writer.write(data)
                        assembled += len(data)
                        if on_assembled is not None:
                            on_assembled(assembled)
                finally:
                    close = getattr(stream, "close", None)
                    if callable(close):
                        close()
            writer.finish(cancelled=cancelled)
            writer = None
            uploader.move(final_part, final_path)
        except GofileError:
            if writer is not None:
                writer.abort()
            uploader.delete_quietly(final_part)
            raise
        except RcloneError as exc:
            if writer is not None:
                writer.abort()
            uploader.delete_quietly(final_part)
            logger.warning("gofile remote assembly failed (%s)", exc.code)
            raise GofileError(
                "gofile_upload_failed",
                f"Envoi de « {item.name} » vers la bibliothèque impossible.",
                "Réessayer plus tard ; vérifier l'espace et la connexion rclone",
            ) from exc
        uploader.purge_quietly(base)


def _remove_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _format_bytes(value: float) -> str:
    size = max(0.0, float(value))
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if size < 1024 or unit == "To":
            return f"{size:.0f} {unit}" if unit == "o" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} To"


def _format_rate(bytes_per_second: float) -> str:
    return f"{_format_bytes(bytes_per_second)}/s"


def _reserve_job_dir(staging_root_rel: str, content_id: str) -> tuple[str, str]:
    """Create ``<staging>/<content_id>[-n]`` and return (relative, absolute)."""
    mount_root = config.MOUNT_PATH
    os.makedirs(resolve_path_within(mount_root, staging_root_rel, must_exist=False), exist_ok=True)
    for index in range(1, 1000):
        name = content_id if index == 1 else f"{content_id}-{index}"
        relative = posixpath.join(staging_root_rel, name)
        absolute = resolve_path_within(mount_root, relative, must_exist=False)
        try:
            os.makedirs(absolute, exist_ok=False)
        except FileExistsError:
            continue
        return relative, absolute
    raise GofileError(
        "gofile_staging_full",
        "Impossible de créer un dossier de transit pour ce lien.",
        "Vider le dossier de transit puis réessayer",
    )


def _organize_summary(result: dict[str, Any]) -> dict[str, Any]:
    return {key: result.get(key) for key in _ORGANIZE_EXPORT_KEYS}


def _refresh_remote_paths(paths: list[str], *, recursive: bool = False) -> None:
    """Ask the local rclone RC to re-list directories written outside the mount."""
    try:
        rclone_refresh.refresh_paths_now(paths, recursive=recursive)
    except Exception:  # pragma: no cover - refresh is best effort
        logger.info("gofile remote refresh failed", exc_info=True)


def _cleanup_staging(
    uploader: RcloneRemote | None,
    job_dir_abs: str | None,
    job_dir_rel: str | None,
) -> None:
    """Remove a failed import's staging folder, on the remote and in the mount."""
    if uploader is not None and job_dir_rel:
        uploader.purge_quietly(job_dir_rel)
        parent = posixpath.dirname(job_dir_rel)
        _refresh_remote_paths([parent] if parent else [])
    if job_dir_abs:
        shutil.rmtree(job_dir_abs, ignore_errors=True)


def run_gofile_import(
    context: object,
    *,
    url: str,
    password: str = "",
    client: GofileClient | None = None,
    download_id: str | None = None,
    registry: DownloadRegistry | None = None,
) -> dict[str, Any]:
    """Job body: resolve, download, organize and report the import."""
    if not config.GOFILE_ENABLED:
        raise GofileError(
            "gofile_disabled",
            "L'import Gofile est désactivé.",
            "Activer CLOUD_PANEL_GOFILE_ENABLED puis redémarrer Cloud Panel",
        )
    content_id = parse_gofile_url(url)
    password = str(password or "")
    if len(password) > 512:
        raise GofileError(
            "gofile_invalid_url",
            "Mot de passe Gofile invalide.",
            "Vérifier le mot de passe du lien",
        )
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
            # Organize progress counts library items; keep byte progress for
            # the download manager's summary and resume display.
            progress = None
            total = None
        if phase == "downloading" and tracker is not None and progress is not None:
            speed, average, eta = tracker.update(
                int(progress or 0),
                total_bytes=total,
            )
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
    active_client = client or GofileClient(token=config.GOFILE_TOKEN)
    uploader: RcloneRemote | None = None
    job_dir_rel: str | None = None
    job_dir_abs: str | None = None
    stage = "resolving"
    resumable_transport = False
    if active_registry is not None and download_id:
        active_registry.update(
            download_id,
            status="running",
            phase="resolving",
            message="Résolution du lien Gofile…",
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
            raise GofileError("gofile_paused", "Téléchargement mis en pause.", "Reprendre")
        if initial_intent == "cancel":
            raise GofileError("gofile_cancelled", "Téléchargement annulé.", "Relancer l'import")
        upload_mode = config.GOFILE_UPLOAD_MODE
        if upload_mode == "rclone":
            try:
                uploader = RcloneRemote()
            except RcloneError:
                raise GofileError(
                    "gofile_upload_unconfigured",
                    "L'envoi direct vers rclone n'est pas configuré.",
                    "Renseigner CLOUD_PANEL_RCLONE_REMOTE (ex. ultracc:downloads) puis redémarrer Cloud Panel",
                ) from None
        elif upload_mode != "mount":
            logger.warning("unknown gofile upload mode %r, falling back to mount", upload_mode)
        resumable_transport = uploader is not None and download_id is not None
        report(message="Résolution du lien Gofile…", progress=0, total=None, data={"phase": "resolving"})
        files = active_client.resolve(content_id, password=password or None)
        if not files:
            raise GofileError(
                "gofile_empty",
                "Ce lien Gofile ne contient aucun fichier.",
                "Vérifier le lien",
            )
        if active_registry is not None and download_id:
            first_name = files[0].name if files else "Lien Gofile"
            label = first_name if len(files) == 1 else f"{first_name} (+{len(files) - 1})"
            active_registry.update(download_id, label=label, fileCount=len(files), persist=True)
        if uploader is None and config.GOFILE_MOUNT_MAX_FILE_BYTES:
            oversized = next(
                (item for item in files if item.size > config.GOFILE_MOUNT_MAX_FILE_BYTES),
                None,
            )
            if oversized is not None:
                raise GofileError(
                    "gofile_too_large_for_mount",
                    (
                        f"Le fichier « {oversized.name} » ({_format_bytes(oversized.size)}) dépasse "
                        "la limite du transit par le montage "
                        f"({_format_bytes(config.GOFILE_MOUNT_MAX_FILE_BYTES)})."
                    ),
                    "Passer CLOUD_PANEL_GOFILE_UPLOAD_MODE à rclone pour envoyer directement vers la bibliothèque",
                )
        total_bytes = sum(item.size for item in files)
        file_count = len(files)
        logger.info(
            "gofile_import_start content=%s files=%d total=%s mode=%s",
            content_id,
            file_count,
            _format_bytes(total_bytes),
            "rclone" if uploader is not None else "mount",
        )
        stored_staging = ""
        if active_registry is not None and download_id and resumable_transport:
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
            job_dir_rel, job_dir_abs = _reserve_job_dir(staging_root_rel, content_id)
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
        if tracker is not None:
            tracker.reset(0)

        def emit_download(force: bool, *, index: int, name: str, file_bytes: int) -> None:
            nonlocal last_report, last_log, last_log_bytes
            now = time.monotonic()
            log_elapsed = now - last_log
            if log_elapsed >= config.GOFILE_LOG_INTERVAL_SECONDS:
                instant = (done_bytes - last_log_bytes) / log_elapsed
                average = done_bytes / max(now - started_at, 0.001)
                percent = (done_bytes / total_bytes * 100.0) if total_bytes > 0 else 0.0
                logger.info(
                    "gofile_speed file=%r index=%d/%d done=%s/%s (%.1f%%) speed=%s average=%s",
                    name,
                    index,
                    file_count,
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
                message=f"Téléchargement de {name} ({index}/{file_count})",
                progress=done_bytes,
                total=total_bytes or None,
                data={
                    "phase": "downloading",
                    "file": name,
                    "fileIndex": index,
                    "fileCount": file_count,
                    "fileBytes": file_bytes,
                    "doneBytes": done_bytes,
                    "totalBytes": total_bytes,
                },
            )

        existing_remote: dict[str, int] = {}
        if resumable_transport and uploader is not None and job_dir_rel:
            existing_remote = uploader.list_files(job_dir_rel, recursive=True)

        downloaded = 0
        for index, item in enumerate(files, start=1):
            if cancelled():
                raise GofileError("gofile_cancelled", "Téléchargement annulé.", "Relancer l'import")
            target_parts = (*item.parts, item.name)
            target_rel = posixpath.join(*target_parts)
            destination = resolve_path_within(
                config.MOUNT_PATH,
                posixpath.join(job_dir_rel, *target_parts),
                must_exist=False,
            )
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if resumable_transport and existing_remote.get(target_rel) == item.size:
                done_bytes += item.size
                if tracker is not None:
                    tracker.reset(done_bytes)
                downloaded += 1
                emit_download(True, index=index, name=item.name, file_bytes=item.size)
                continue
            emit_download(True, index=index, name=item.name, file_bytes=0)
            # One-element tracker: the callback cannot rebind the loop local.
            tracker_file = [0]
            last_assembly_report = [0.0]

            def on_chunk(count: int, *, item: GofileFile = item, index: int = index, tracker_file: list[int] = tracker_file) -> None:
                nonlocal done_bytes
                tracker_file[0] += count
                done_bytes += count
                if config.GOFILE_MAX_FILE_BYTES and tracker_file[0] > config.GOFILE_MAX_FILE_BYTES:
                    raise GofileError(
                        "gofile_too_large",
                        f"Le fichier « {item.name} » dépasse la taille maximale autorisée.",
                        "Augmenter CLOUD_PANEL_GOFILE_MAX_FILE_BYTES ou retirer la limite",
                    )
                emit_download(False, index=index, name=item.name, file_bytes=tracker_file[0])

            if resumable_transport and uploader is not None:
                file_key = hashlib.sha256(
                    (item.file_id or item.relative_path).encode("utf-8")
                ).hexdigest()[:16]
                parts_relative = posixpath.join(parts_root_rel, str(download_id), file_key)

                def on_existing(
                    count: int,
                    *,
                    item: GofileFile = item,
                    index: int = index,
                    tracker_file: list[int] = tracker_file,
                ) -> None:
                    nonlocal done_bytes
                    if count:
                        tracker_file[0] += count
                        done_bytes += count
                        if tracker is not None:
                            tracker.reset(done_bytes)
                    emit_download(True, index=index, name=item.name, file_bytes=tracker_file[0])

                def on_phase(
                    phase: str,
                    *,
                    item: GofileFile = item,
                    index: int = index,
                ) -> None:
                    if phase != "assembling":
                        return
                    report(
                        message=f"Assemblage de {item.name}…",
                        progress=done_bytes,
                        total=total_bytes or None,
                        data={
                            "phase": "assembling",
                            "file": item.name,
                            "fileIndex": index,
                            "fileCount": file_count,
                            "fileBytes": item.size,
                            "doneBytes": done_bytes,
                            "totalBytes": total_bytes,
                        },
                    )

                def on_assembled(
                    copied: int,
                    *,
                    item: GofileFile = item,
                    index: int = index,
                    last: list[float] = last_assembly_report,
                ) -> None:
                    now = time.monotonic()
                    if now - last[0] < 0.25:
                        return
                    last[0] = now
                    report(
                        message=f"Assemblage de {item.name}…",
                        progress=done_bytes,
                        total=total_bytes or None,
                        data={
                            "phase": "assembling",
                            "file": item.name,
                            "fileIndex": index,
                            "fileCount": file_count,
                            "fileBytes": item.size,
                            "assembledBytes": copied,
                            "doneBytes": done_bytes,
                            "totalBytes": total_bytes,
                        },
                    )

                active_client.download_remote_chunked(
                    item,
                    posixpath.join(job_dir_rel, *target_parts),
                    uploader=uploader,
                    parts_relative=parts_relative,
                    on_chunk=on_chunk,
                    on_existing=on_existing,
                    on_phase=on_phase,
                    on_assembled=on_assembled,
                    cancelled=cancelled,
                    content_id=content_id,
                    password=password or None,
                )
            elif uploader is not None:
                active_client.download_remote(
                    item,
                    posixpath.join(job_dir_rel, *target_parts),
                    uploader=uploader,
                    on_chunk=on_chunk,
                    cancelled=cancelled,
                    content_id=content_id,
                    password=password or None,
                )
            else:
                active_client.download(item, destination, on_chunk=on_chunk, cancelled=cancelled)
            downloaded += 1
            emit_download(True, index=index, name=item.name, file_bytes=tracker_file[0])

        if resumable_transport and uploader is not None and download_id:
            uploader.purge_quietly(posixpath.join(parts_root_rel, str(download_id)))
        if uploader is not None:
            # Files were written outside the mount by rclone: refresh the VFS
            # listing before the organizer scans the staging folder.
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
                    message = "Contenu Gofile téléchargé et rangé dans la bibliothèque."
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

        # Make the new state visible to every panel, exactly like a completed
        # organize or upload does.
        refresh_paths: list[str] = [job_dir_rel]
        if library_root:
            refresh_paths.extend(
                posixpath.join(library_root, name) for name in ("Films", "Series", "Jeux", "Livres")
            )
        try:
            invalidate_after_mutation(*refresh_paths)
            if uploader is not None:
                _refresh_remote_paths([job_dir_rel], recursive=True)
            if outcome == "organized":
                _prune_empty_dirs(job_dir_abs, os.path.dirname(job_dir_abs))
        except Exception:  # pragma: no cover - refresh is best effort
            logger.info("gofile post-import refresh failed", exc_info=True)

        result = {
            "outcome": outcome,
            "reason": reason,
            "contentId": content_id,
            "stagingPath": job_dir_rel if outcome == "review" else "",
            "files": downloaded,
            "bytes": total_bytes,
            "totals": plan_summary,
            "organized": _organize_summary(organize_result) if organize_result else None,
            "message": message,
        }
        logger.info(
            "gofile_import_done content=%s outcome=%s files=%d bytes=%d",
            content_id,
            outcome,
            downloaded,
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
                    "gofile_paused",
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
                    "gofile_cancelled",
                    "Téléchargement annulé.",
                    "Relancer l'import",
                ) from exc
            if not resumable_transport and stage == "downloading" and job_dir_abs:
                _cleanup_staging(uploader, job_dir_abs, job_dir_rel)
            if isinstance(exc, GofileError):
                public = exc.public_error
            else:
                logger.exception("gofile import failed")
                public = {
                    "code": "job_failed",
                    "message": "Le téléchargement a échoué.",
                    "recovery": "Vérifier les journaux puis réessayer",
                }
            active_registry.update(
                download_id,
                status="failed",
                speed=0,
                averageSpeed=0,
                etaSeconds=None,
                message=public["message"],
                error=public,
                finishedAt=utc_now(),
                persist=True,
            )
            active_registry.clear_controls(download_id)
            raise
        if stage == "downloading" and job_dir_abs:
            _cleanup_staging(uploader, job_dir_abs, job_dir_rel)
        if not isinstance(exc, GofileError):
            logger.exception("gofile import failed")
        raise
    finally:
        if own_client:
            active_client.close()


def _prune_empty_dirs(*directories: str | None) -> None:
    for directory in directories:
        if not directory:
            continue
        try:
            os.rmdir(directory)
        except OSError:
            pass
