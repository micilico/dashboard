from __future__ import annotations

import asyncio
import logging
import os
from typing import Any
from urllib.parse import quote

import anyio
from starlette.datastructures import MutableHeaders
from starlette.responses import FileResponse
from starlette.types import Send

from . import config, rclone_stream
from .config import DOWNLOAD_CHUNK_SIZE

logger = logging.getLogger("cloud_panel.file_response")

# ``limiter`` is an ``anyio.CapacityLimiter``; None keeps Starlette's default.
DownloadLimiter = Any

_UNAVAILABLE_BODY = b"File not available"
_UNAVAILABLE_HEADERS = [
    (b"content-type", b"text/plain; charset=utf-8"),
    (b"content-length", str(len(_UNAVAILABLE_BODY)).encode("latin-1")),
]


def rclone_stream_target(file_path: str | os.PathLike[str]) -> tuple[str, str] | None:
    """Map a mount-local path to ``(remote:path, /url/path)``.

    Returns None outside MOUNT_PATH or when direct rclone streaming is not
    configured, in which case the caller keeps the local FUSE read path.
    """
    if not config.RCLONE_STREAM_ENABLED or not config.RCLONE_REMOTE or not config.RCLONE_BIN:
        return None
    mount = os.path.realpath(config.MOUNT_PATH)
    path = os.path.realpath(os.fspath(file_path))
    try:
        if os.path.commonpath((mount, path)) != mount:
            return None
    except ValueError:
        return None
    rel = os.path.relpath(path, mount)
    if not rel or rel == "." or rel == ".." or rel.startswith(".." + os.sep):
        return None
    rel_url = rel.replace(os.sep, "/")
    remote_target = f"{config.RCLONE_REMOTE.rstrip('/')}/{rel_url}"
    return remote_target, "/" + quote(rel_url, safe="/")


def rclone_remote_path(file_path: str | os.PathLike[str]) -> str | None:
    """Map a mount-local path to the equivalent ``remote:path`` string."""
    target = rclone_stream_target(file_path)
    return target[0] if target is not None else None


class StreamingFileResponse(FileResponse):
    """``FileResponse`` tuned for remote (rclone/FUSE) mounts.

    * Large downloads are streamed straight from the remote with ``rclone cat``
      over a dedicated SSH connection, bypassing the single FUSE mount's SFTP
      ceiling. Concurrent downloads each get their own connection.
    * Smaller files and small range requests keep the local FUSE read path
      (``DOWNLOAD_CHUNK_SIZE`` = 1 MiB reads on a dedicated limiter).
    * The source is opened before the status line is sent, so a vanished file
      answers 404 instead of truncating a "successful" download.
    """

    chunk_size = DOWNLOAD_CHUNK_SIZE

    def __init__(self, *args: Any, limiter: DownloadLimiter | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.limiter = limiter
        target = rclone_stream_target(self.path)
        self._rclone_remote = target[0] if target is not None else None
        self._rclone_url_path = target[1] if target is not None else None

    async def _run_sync(self, func: Any, *args: Any) -> Any:
        return await anyio.to_thread.run_sync(func, *args, limiter=self.limiter)

    async def _handle_simple(self, send: Send, send_header_only: bool, send_pathsend: bool) -> None:
        await self._send(send, self.status_code, self.raw_headers, 0, None, send_header_only)

    async def _handle_single_range(
        self,
        send: Send,
        start: int,
        end: int,
        file_size: int,
        send_header_only: bool,
    ) -> None:
        headers = MutableHeaders(raw=list(self.raw_headers))
        headers["content-range"] = f"bytes {start}-{end - 1}/{file_size}"
        headers["content-length"] = str(end - start)
        await self._send(send, 206, headers.raw, start, end, send_header_only)

    def _requested_length(self, start: int, end: int | None) -> int:
        if end is not None:
            return max(0, end - start)
        if self.stat_result is not None:
            return max(0, self.stat_result.st_size - start)
        try:
            return max(0, int(self.headers.get("content-length") or 0) - start)
        except ValueError:
            return 0

    async def _send(
        self,
        send: Send,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        start: int,
        end: int | None,
        send_header_only: bool,
    ) -> None:
        remote = self._rclone_remote
        length = self._requested_length(start, end)
        if remote and length >= config.RCLONE_STREAM_MIN_BYTES:
            if send_header_only:
                await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
            if (
                config.RCLONE_STREAM_STREAMS > 1
                and self._rclone_url_path
                and await self._send_rclone_proxy(
                    send, status_code, raw_headers, start, end, remote, self._rclone_url_path
                )
            ):
                return
            if await self._send_rclone(send, status_code, raw_headers, start, end, remote):
                return
            # rclone failed before sending anything: fall back to the mount.
        await self._send_local(send, status_code, raw_headers, start, end, send_header_only)

    async def _send_rclone_proxy(
        self,
        send: Send,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        start: int,
        end: int | None,
        remote: str,
        url_path: str,
    ) -> bool:
        upstream_headers: dict[str, str] = {}
        if end is not None:
            upstream_headers["Range"] = f"bytes={start}-{end - 1}"
        elif start:
            upstream_headers["Range"] = f"bytes={start}-"
        expected = None if end is None else end - start
        for attempt in range(3):
            url = await rclone_stream.pool.next_url()
            if not url:
                return False
            headers_sent = False
            try:
                async with rclone_stream.pool.client().stream(
                    "GET", url + url_path, headers=upstream_headers
                ) as response:
                    wanted_status = 206 if upstream_headers else 200
                    if response.status_code != wanted_status:
                        raise RuntimeError(f"http_status={response.status_code}")
                    iterator = response.aiter_raw().__aiter__()
                    try:
                        chunk = await iterator.__anext__()
                    except StopAsyncIteration:
                        chunk = b""
                    if not chunk and expected != 0:
                        raise RuntimeError("empty_body")
                    await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
                    headers_sent = True
                    # Coalesce rclone's small HTTP writes into chunk_size
                    # (1 MiB) ASGI messages: small writes through Caddy/HTTP2
                    # over the internet capped throughput around 15 Mo/s.
                    sent = 0
                    pending = bytearray()

                    async def flush(force: bool = False) -> None:
                        while len(pending) >= self.chunk_size or (force and pending):
                            take = self.chunk_size if len(pending) >= self.chunk_size else len(pending)
                            body_out = bytes(pending[:take])
                            del pending[:take]
                            await send({"type": "http.response.body", "body": body_out, "more_body": True})

                    while chunk:
                        if expected is not None:
                            remaining = expected - sent
                            if remaining <= 0:
                                break
                            if len(chunk) > remaining:
                                chunk = chunk[:remaining]
                        pending.extend(chunk)
                        sent += len(chunk)
                        await flush()
                        if expected is not None and sent >= expected:
                            break
                        try:
                            chunk = await iterator.__anext__()
                        except StopAsyncIteration:
                            break
                    if expected is not None and sent < expected:
                        raise RuntimeError(f"short_read {sent}/{expected}")
                    await flush(force=True)
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    return True
            except Exception as exc:
                logger.warning(
                    "rclone_http_stream_failed url=%r remote=%r attempt=%d error=%s",
                    url,
                    remote,
                    attempt + 1,
                    exc,
                )
                if headers_sent:
                    raise
                await rclone_stream.pool.restart_url(url)
                await asyncio.sleep(0.1)
        return False

    async def _send_rclone(
        self,
        send: Send,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        start: int,
        end: int | None,
        remote: str,
    ) -> bool:
        cmd = [config.RCLONE_BIN, "cat", "--log-level", "ERROR"]
        if config.RCLONE_CONFIG:
            cmd += ["--config", config.RCLONE_CONFIG]
        if config.RCLONE_STREAM_BUFFER_SIZE:
            cmd += ["--buffer-size", config.RCLONE_STREAM_BUFFER_SIZE]
        if start:
            cmd += ["--offset", str(start)]
        if end is not None:
            cmd += ["--count", str(end - start)]
        cmd.append(remote)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            logger.warning("rclone_stream_spawn_failed bin=%r error=%s", cmd[0], exc)
            return False
        stdout = proc.stdout
        stderr = proc.stderr
        assert stdout is not None and stderr is not None
        try:
            first = await stdout.read(self.chunk_size)
            if not first:
                code = await proc.wait()
                if code != 0:
                    detail = await self._stderr_tail(stderr)
                    logger.warning("rclone_stream_failed remote=%r code=%s detail=%s", remote, code, detail)
                    return False
            await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
            remaining = None if end is None else end - start
            chunk = first
            while chunk:
                if remaining is not None:
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        chunk = chunk[:remaining]
                    remaining -= len(chunk)
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                if remaining is not None and remaining <= 0:
                    break
                read_size = self.chunk_size if remaining is None else min(self.chunk_size, remaining)
                if read_size <= 0:
                    break
                chunk = await stdout.read(read_size)
            code = await proc.wait()
            if code != 0:
                detail = await self._stderr_tail(stderr)
                logger.warning("rclone_stream_exit remote=%r code=%s detail=%s", remote, code, detail)
            elif remaining is not None and remaining > 0:
                logger.warning("rclone_stream_short remote=%r missing=%d", remote, remaining)
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return True
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            for stream in (stdout, stderr):
                try:
                    stream.close()
                except Exception:
                    pass

    @staticmethod
    async def _stderr_tail(stderr: asyncio.StreamReader) -> str:
        try:
            raw = await asyncio.wait_for(stderr.read(), timeout=1.0)
        except Exception:
            return ""
        lines = [line.strip() for line in raw.decode("utf-8", "replace").splitlines() if line.strip()]
        return lines[-1][:200] if lines else ""

    async def _send_local(
        self,
        send: Send,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        start: int,
        end: int | None,
        send_header_only: bool,
    ) -> None:
        try:
            handle = await self._run_sync(open, self.path, "rb")
        except OSError:
            await send({"type": "http.response.start", "status": 404, "headers": _UNAVAILABLE_HEADERS})
            await send({"type": "http.response.body", "body": _UNAVAILABLE_BODY, "more_body": False})
            return

        try:
            await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
            if send_header_only:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
            if start:
                await self._run_sync(handle.seek, start)
            remaining = None if end is None else end - start
            while True:
                size = self.chunk_size if remaining is None else min(self.chunk_size, remaining)
                if size <= 0:
                    break
                chunk = await self._run_sync(handle.read, size)
                if not chunk:
                    break
                if remaining is not None:
                    remaining -= len(chunk)
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            await self._run_sync(handle.close)
