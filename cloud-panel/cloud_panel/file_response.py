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
                and await self._send_rclone_parallel(
                    send, status_code, raw_headers, start, length, remote, self._rclone_url_path
                )
            ):
                return
            if await self._send_rclone(send, status_code, raw_headers, start, end, remote):
                return
            # rclone failed before sending anything: fall back to the mount.
        await self._send_local(send, status_code, raw_headers, start, end, send_header_only)

    async def _send_rclone_parallel(
        self,
        send: Send,
        status_code: int,
        raw_headers: list[tuple[bytes, bytes]],
        start: int,
        total: int,
        remote: str,
        url_path: str,
    ) -> bool:
        streams = max(1, config.RCLONE_STREAM_STREAMS)
        block_size = max(256 * 1024, config.RCLONE_STREAM_BLOCK_BYTES)
        if streams <= 1 or total <= 0:
            return False
        urls = await rclone_stream.pool.ensure()
        if len(urls) < 2:
            return False
        nblocks = (total + block_size - 1) // block_size
        workers = min(streams, len(urls), nblocks)
        pending: dict[int, asyncio.Task[bytes]] = {}
        next_block = 0

        async def fetch(index: int) -> bytes:
            offset = index * block_size
            length = min(block_size, total - offset)
            file_start = start + offset
            daemon_index = index % workers
            for attempt in range(3):
                url = await rclone_stream.pool.url_for(daemon_index)
                if not url:
                    break
                try:
                    return await rclone_stream.fetch_block(
                        url, url_path, file_start, file_start + length - 1
                    )
                except Exception as exc:
                    logger.warning(
                        "rclone_http_block_failed remote=%r block=%d attempt=%d error=%s",
                        remote,
                        index,
                        attempt + 1,
                        exc,
                    )
                    await rclone_stream.pool.restart(daemon_index)
                    if attempt < 2:
                        await asyncio.sleep(0.2)
            raise RuntimeError(f"rclone http block {index} failed")

        def schedule() -> None:
            nonlocal next_block
            while len(pending) < workers and next_block < nblocks:
                index = next_block
                next_block += 1
                pending[index] = asyncio.create_task(fetch(index))

        schedule()
        try:
            task0 = pending.pop(0)
            try:
                first = await task0
            except Exception as exc:
                logger.warning("rclone_http_first_block_failed remote=%r error=%s", remote, exc)
                return False
            await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
            await send({"type": "http.response.body", "body": first, "more_body": True})
            schedule()
            for index in range(1, nblocks):
                task = pending.pop(index, None)
                if task is None:
                    task = asyncio.create_task(fetch(index))
                data = await task
                await send({"type": "http.response.body", "body": data, "more_body": True})
                schedule()
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return True
        finally:
            for task in pending.values():
                task.cancel()
            if pending:
                await asyncio.gather(*pending.values(), return_exceptions=True)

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
