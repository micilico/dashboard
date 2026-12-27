"""Local `rclone serve http` daemon pool for direct downloads.

Reading through the FUSE mount or a single `rclone cat` process caps around
10-20 Mo/s. Each local daemon owns one persistent SSH connection and serves a
whole ranged HTTP request at ~40 Mo/s; concurrent downloads are spread across
the daemons round-robin.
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
        self._rr = 0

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

    async def next_url(self) -> str:
        urls = await self.ensure()
        if not urls:
            return ""
        url = urls[self._rr % len(urls)]
        self._rr += 1
        return url

    async def restart_url(self, url: str) -> None:
        if not self._enabled() or not url:
            return
        async with self._lock:
            for index, daemon in enumerate(self._daemons):
                if daemon.url == url:
                    proc = daemon.proc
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
                    break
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
