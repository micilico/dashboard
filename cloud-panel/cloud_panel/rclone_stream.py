"""Local `rclone serve http` daemon pool for parallel ranged downloads.

A single SFTP connection tops out around 10-20 Mo/s, while several separate
connections scale to ~40 Mo/s. Each daemon owns one persistent SSH connection;
the streaming response fetches fixed-size blocks from the daemons in parallel
and sends them in order.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from dataclasses import dataclass

import httpx

from . import config

logger = logging.getLogger("cloud_panel.rclone_stream")


@dataclass
class _Daemon:
    proc: asyncio.subprocess.Process | None = None
    url: str = ""


class RcloneHttpPool:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._daemons: list[_Daemon] = []
        self._client: httpx.AsyncClient | None = None

    def _enabled(self) -> bool:
        return bool(
            config.RCLONE_STREAM_ENABLED
            and config.RCLONE_REMOTE
            and config.RCLONE_BIN
            and config.RCLONE_STREAM_STREAMS > 1
        )

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    async def _spawn(self) -> _Daemon | None:
        port = self._free_port()
        cmd = [config.RCLONE_BIN, "serve", "http"]
        if config.RCLONE_CONFIG:
            cmd += ["--config", config.RCLONE_CONFIG]
        if config.RCLONE_CACHE_DIR:
            cmd += ["--cache-dir", config.RCLONE_CACHE_DIR]
        cmd += [
            "--addr",
            f"127.0.0.1:{port}",
            "--read-only",
            "--vfs-cache-mode",
            "off",
            "--log-level",
            "ERROR",
            config.RCLONE_REMOTE,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("rclone_http_spawn_failed bin=%r error=%s", config.RCLONE_BIN, exc)
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline:
            if proc.returncode is not None:
                logger.warning("rclone_http_exited code=%s", proc.returncode)
                return None
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port), timeout=0.3
                )
                del reader
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
                return _Daemon(proc=proc, url=f"http://127.0.0.1:{port}")
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.1)
        try:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass
        logger.warning("rclone_http_not_listening port=%s", port)
        return None

    async def ensure(self) -> list[str]:
        if not self._enabled():
            return []
        async with self._lock:
            if not self._daemons:
                self._daemons = [_Daemon() for _ in range(config.RCLONE_STREAM_STREAMS)]
            missing = [
                index
                for index, daemon in enumerate(self._daemons)
                if daemon.proc is None or daemon.proc.returncode is not None or not daemon.url
            ]
            if missing:
                spawned = await asyncio.gather(*(self._spawn() for _ in missing))
                for index, daemon in zip(missing, spawned):
                    self._daemons[index] = daemon or _Daemon()
            return [daemon.url for daemon in self._daemons if daemon.url]

    async def url_for(self, index: int) -> str:
        urls = await self.ensure()
        if not urls:
            return ""
        return urls[index % len(urls)]

    async def restart(self, index: int) -> None:
        if not self._enabled():
            return
        async with self._lock:
            if index < len(self._daemons):
                proc = self._daemons[index].proc
                if proc is not None and proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await proc.wait()
                    except Exception:
                        pass
                self._daemons[index] = _Daemon()
        await self.ensure()

    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            streams = max(config.RCLONE_STREAM_STREAMS, 2)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(300.0, connect=5.0),
                limits=httpx.Limits(
                    max_connections=streams * 2,
                    max_keepalive_connections=streams,
                ),
                trust_env=False,
            )
        return self._client


pool = RcloneHttpPool()


async def fetch_block(url: str, url_path: str, start: int, end: int) -> bytes:
    """Fetch one inclusive byte range from a local rclone HTTP daemon."""
    length = end - start + 1
    if start < 0 or length <= 0:
        raise ValueError("invalid range")
    async with pool.client().stream(
        "GET",
        url + url_path,
        headers={"Range": f"bytes={start}-{end}"},
    ) as response:
        if response.status_code not in (200, 206):
            raise RuntimeError(f"http_status={response.status_code}")
        if response.status_code == 200 and start != 0:
            raise RuntimeError("server ignored Range")
        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buffer) + len(chunk) > length:
                need = length - len(buffer)
                if need > 0:
                    buffer.extend(chunk[:need])
                break
            buffer.extend(chunk)
            if len(buffer) >= length:
                break
        if len(buffer) != length:
            raise RuntimeError(f"short_read {len(buffer)}/{length}")
        return bytes(buffer)
