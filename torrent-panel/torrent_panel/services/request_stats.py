"""Context-local request counters isolated per workflow/task.

A scope collects qBittorrent/rclone call counts and summed durations for
exactly one logical workflow. The current scope lives in a
:class:`contextvars.ContextVar`, so asyncio tasks -- each of which runs in
its own copied context -- can record concurrently without leaking counts
into one another. That context isolation is the mechanism; no locking is
needed because a scope is only mutated from the task that owns its context.

Entering a nested scope replaces the outer scope for the duration of the
inner ``with`` block: records made inside go to the inner scope only, and
exiting the inner scope restores the outer scope (via the contextvar token).
There is no merging between scopes.

Endpoint keys are API path templates only (for example
``"/api/v2/torrents/files"``). Callers must never pass query params, hashes,
full URLs or any other payload data as the endpoint.
"""

from __future__ import annotations

import contextvars
from typing import Any


class RequestStatsScope:
    """Mutable counters for one workflow; use as a context manager."""

    def __init__(self) -> None:
        self.qbit: dict[str, dict[str, Any]] = {}
        self.rclone: dict[str, dict[str, Any]] = {}
        self.rclone_coalesced_calls: int = 0
        self.rclone_follower_wait_seconds: float = 0.0
        self._token: contextvars.Token[RequestStatsScope | None] | None = None

    def __enter__(self) -> RequestStatsScope:
        self._token = _CURRENT.set(self)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._token is not None:
            _CURRENT.reset(self._token)
            self._token = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "qbit": {
                key: {
                    "calls": value["calls"],
                    "durationSeconds": round(float(value["durationSeconds"]), 6),
                }
                for key, value in self.qbit.items()
            },
            "rclone": {
                key: {
                    "calls": value["calls"],
                    "durationSeconds": round(float(value["durationSeconds"]), 6),
                }
                for key, value in self.rclone.items()
            },
            "rcloneCoalescedCalls": self.rclone_coalesced_calls,
            "rcloneFollowerWaitSeconds": round(float(self.rclone_follower_wait_seconds), 6),
        }


_CURRENT: contextvars.ContextVar[RequestStatsScope | None] = contextvars.ContextVar(
    "torrent_panel_request_stats_current",
    default=None,
)


def request_stats_scope() -> RequestStatsScope:
    """Create a new scope; enter it with ``with`` to make it current."""
    return RequestStatsScope()


def _record(store: dict[str, dict[str, Any]], endpoint: str, duration_seconds: float) -> None:
    entry = store.get(endpoint)
    if entry is None:
        entry = {"calls": 0, "durationSeconds": 0.0}
        store[endpoint] = entry
    entry["calls"] += 1
    entry["durationSeconds"] += float(duration_seconds)


def record_qbit_request(endpoint: str, duration_seconds: float) -> None:
    """Record one logical qBittorrent request; no-op without a scope."""
    scope = _CURRENT.get()
    if scope is None:
        return
    _record(scope.qbit, endpoint, duration_seconds)


def record_rclone_request(endpoint: str, duration_seconds: float) -> None:
    """Record one logical rclone request; no-op without a scope."""
    scope = _CURRENT.get()
    if scope is None:
        return
    _record(scope.rclone, endpoint, duration_seconds)


def record_rclone_coalesced(wait_seconds: float = 0.0) -> None:
    """Record one rclone call served by coalescing; no-op without a scope.

    ``wait_seconds`` is how long this follower waited for the leader's
    physical call to finish (0.0 when the caller does not measure it).
    """
    scope = _CURRENT.get()
    if scope is None:
        return
    scope.rclone_coalesced_calls += 1
    scope.rclone_follower_wait_seconds += float(wait_seconds)


def rclone_coalesced_count() -> int:
    """Coalesced rclone calls recorded in the current scope (0 without)."""
    scope = _CURRENT.get()
    return scope.rclone_coalesced_calls if scope is not None else 0


def current_snapshot() -> dict[str, Any]:
    """Snapshot of the current scope, or an empty-shaped snapshot if none."""
    scope = _CURRENT.get()
    if scope is None:
        return {"qbit": {}, "rclone": {}, "rcloneCoalescedCalls": 0, "rcloneFollowerWaitSeconds": 0.0}
    return scope.snapshot()
