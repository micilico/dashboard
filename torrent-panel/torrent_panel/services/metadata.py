"""Backend-only media identification using Jellyfin first, TMDB second."""

from __future__ import annotations

import asyncio
import contextvars
import re
import time
import unicodedata
from typing import Any

import httpx

from ..config import (
    JELLYFIN_API_KEY,
    JELLYFIN_API_URL,
    MEDIA_METADATA_CACHE_TTL_SECONDS,
    MEDIA_METADATA_CACHE_MAX_ENTRIES,
    MEDIA_METADATA_TIMEOUT_SECONDS,
    TMDB_API_KEY,
    TMDB_API_URL,
)


def _tokens(value: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9]+", value.casefold()) if token not in {"the", "a", "of"}}


def _score(query: str, candidate: str, year: str | None, candidate_year: Any) -> float:
    query_tokens = _tokens(query)
    candidate_tokens = _tokens(candidate)
    if not query_tokens or not candidate_tokens:
        return 0.0
    overlap = len(query_tokens & candidate_tokens) / len(query_tokens | candidate_tokens)
    if year and str(candidate_year or "") == str(year):
        overlap += 0.25
    return min(1.0, overlap)


def _normalized_title(value: str) -> str:
    """Create a stable comparison key without changing the displayed title."""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.findall(r"[a-z0-9]+", plain.casefold()))


def _same_candidate(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if _normalized_title(str(left.get("title") or "")) != _normalized_title(str(right.get("title") or "")):
        return False
    left_year = str(left.get("year") or "")
    right_year = str(right.get("year") or "")
    return left_year == right_year


def _deduplicate_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge identical Jellyfin/TMDB matches before ambiguity is calculated."""
    priority = {"jellyfin": 0, "tmdb": 1}
    unique: list[dict[str, Any]] = []
    for candidate in candidates:
        duplicate = next((item for item in unique if _same_candidate(item, candidate)), None)
        if duplicate is None:
            unique.append(candidate)
            continue
        candidate_priority = priority.get(str(candidate.get("source") or ""), 2)
        duplicate_priority = priority.get(str(duplicate.get("source") or ""), 2)
        if candidate_priority < duplicate_priority or (
            candidate_priority == duplicate_priority and float(candidate.get("score", 0)) > float(duplicate.get("score", 0))
        ):
            unique[unique.index(duplicate)] = candidate
    return unique


# Internal channel from _resolve_uncached to _resolve_and_cache within the
# same task: the timed implementation records per-endpoint durations here so
# _resolve_and_cache can attach them to the leader outcome. A replaced
# _resolve_uncached (subclass/testdouble) leaves this unset -> None durations.
_ENDPOINT_SECONDS: contextvars.ContextVar[dict[str, float | None] | None] = contextvars.ContextVar(
    "torrent_panel_metadata_endpoint_seconds",
    default=None,
)


class MediaMetadataResolver:
    """Cache and bound metadata lookups; never returns credentials or URLs."""

    def __init__(self, *, cache_ttl: float = MEDIA_METADATA_CACHE_TTL_SECONDS) -> None:
        self._cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._inflight: dict[
            tuple[str, str, str], asyncio.Task[tuple[dict[str, Any], dict[str, Any]]]
        ] = {}
        self._ttl = max(60.0, cache_ttl)
        self._max_entries = max(1, MEDIA_METADATA_CACHE_MAX_ENTRIES)
        self._limit = asyncio.Semaphore(4)

    @staticmethod
    def _cache_key(title: str, kind: str, year: str | None = None) -> tuple[str, str, str]:
        return (kind, title.casefold().strip(), str(year or ""))

    def peek_cache_outcome(self, title: str, kind: str, year: str | None = None) -> bool:
        """True if a non-expired cached entry exists; never fetches."""
        cached = self._cache.get(self._cache_key(title, kind, year))
        return bool(cached and time.monotonic() - cached[0] < self._ttl)

    async def resolve(self, title: str, kind: str, year: str | None = None) -> dict[str, Any]:
        result, _outcome = await self.resolve_with_outcome(title, kind, year)
        return result

    async def resolve_with_outcome(
        self, title: str, kind: str, year: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        key = self._cache_key(title, kind, year)
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < self._ttl:
            return dict(cached[1]), {
                "cache": "hit",
                "semaphoreWaitSeconds": 0.0,
                "jellyfinSeconds": None,
                "tmdbSeconds": None,
            }
        task = self._inflight.get(key)
        is_leader = task is None
        if is_leader:
            task = asyncio.create_task(self._resolve_and_cache(key, title, kind, year))
            self._inflight[key] = task

            def _discard_inflight(
                _task: asyncio.Task[tuple[dict[str, Any], dict[str, Any]]],
                *,
                _key: tuple[str, str, str] = key,
                _task_ref: asyncio.Task[tuple[dict[str, Any], dict[str, Any]]] = task,
            ) -> None:
                if self._inflight.get(_key) is _task_ref:
                    self._inflight.pop(_key, None)

            task.add_done_callback(_discard_inflight)
        try:
            result, leader_outcome = await asyncio.shield(task)
        finally:
            if task.done() and self._inflight.get(key) is task:
                self._inflight.pop(key, None)
        if is_leader:
            return dict(result), dict(leader_outcome)
        return dict(result), {
            "cache": "inflight",
            "semaphoreWaitSeconds": 0.0,
            "jellyfinSeconds": None,
            "tmdbSeconds": None,
        }

    async def _resolve_and_cache(
        self,
        key: tuple[str, str, str],
        title: str,
        kind: str,
        year: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        _ENDPOINT_SECONDS.set(None)
        semaphore_wait_seconds = 0.0
        semaphore_started_at = time.monotonic()
        async with self._limit:
            semaphore_wait_seconds = time.monotonic() - semaphore_started_at
            result = await self._resolve_uncached(title, kind, year)
        endpoint_seconds = _ENDPOINT_SECONDS.get() or {
            "jellyfinSeconds": None,
            "tmdbSeconds": None,
        }
        outcome: dict[str, Any] = {
            "cache": "miss",
            "semaphoreWaitSeconds": semaphore_wait_seconds,
            "jellyfinSeconds": endpoint_seconds.get("jellyfinSeconds"),
            "tmdbSeconds": endpoint_seconds.get("tmdbSeconds"),
        }
        self._cache[key] = (time.monotonic(), result)
        now = time.monotonic()
        for cached_key, (stored_at, _value) in list(self._cache.items()):
            if now - stored_at >= self._ttl:
                self._cache.pop(cached_key, None)
        if len(self._cache) > self._max_entries:
            for cached_key, _entry in sorted(self._cache.items(), key=lambda item: item[1][0])[: len(self._cache) - self._max_entries]:
                self._cache.pop(cached_key, None)
        return result, outcome

    async def _resolve_uncached(self, title: str, kind: str, year: str | None) -> dict[str, Any]:
        result, durations = await self._resolve_uncached_timed(title, kind, year)
        _ENDPOINT_SECONDS.set(dict(durations))
        return result

    async def _resolve_uncached_timed(
        self, title: str, kind: str, year: str | None
    ) -> tuple[dict[str, Any], dict[str, float | None]]:
        candidates: list[dict[str, Any]] = []
        durations: dict[str, float | None] = {"jellyfinSeconds": None, "tmdbSeconds": None}

        async def _timed_jellyfin(client: httpx.AsyncClient) -> list[dict[str, Any]]:
            started_at = time.monotonic()
            try:
                return await self._jellyfin(client, title, kind)
            finally:
                durations["jellyfinSeconds"] = time.monotonic() - started_at

        async def _timed_tmdb(client: httpx.AsyncClient) -> list[dict[str, Any]]:
            started_at = time.monotonic()
            try:
                return await self._tmdb(client, title, kind, year)
            finally:
                durations["tmdbSeconds"] = time.monotonic() - started_at

        async with httpx.AsyncClient(timeout=httpx.Timeout(MEDIA_METADATA_TIMEOUT_SECONDS), trust_env=False) as client:
            if JELLYFIN_API_KEY and TMDB_API_KEY:
                jellyfin_candidates, tmdb_candidates = await asyncio.gather(
                    _timed_jellyfin(client),
                    _timed_tmdb(client),
                )
                candidates.extend(jellyfin_candidates)
                candidates.extend(tmdb_candidates)
            elif JELLYFIN_API_KEY:
                candidates.extend(await _timed_jellyfin(client))
            elif TMDB_API_KEY:
                candidates.extend(await _timed_tmdb(client))
        ranked = sorted(
            ({**item, "score": _score(title, str(item.get("title") or ""), year, item.get("year"))} for item in candidates),
            key=lambda item: float(item["score"]),
            reverse=True,
        )
        ranked = sorted(
            _deduplicate_candidates(ranked),
            key=lambda item: float(item["score"]),
            reverse=True,
        )
        if not ranked:
            return {"status": "heuristic", "confidence": "heuristic"}, durations
        best = ranked[0]
        second_score = float(ranked[1]["score"]) if len(ranked) > 1 else 0.0
        confidence = "certain" if best["score"] >= 0.85 and best["score"] - second_score >= 0.1 else "ambiguous"
        return {
            "status": "resolved" if confidence == "certain" else "ambiguous",
            "confidence": confidence,
            "title": best.get("title", ""),
            "year": str(best.get("year") or "") or None,
            "source": best.get("source", ""),
        }, durations

    async def _jellyfin(self, client: httpx.AsyncClient, title: str, kind: str) -> list[dict[str, Any]]:
        item_type = "Movie" if kind == "film" else "Series"
        try:
            response = await client.get(
                f"{JELLYFIN_API_URL.rstrip('/')}/Items",
                params={"SearchTerm": title, "IncludeItemTypes": item_type, "Recursive": "true", "Limit": "5"},
                headers={"X-Emby-Token": JELLYFIN_API_KEY},
            )
            if response.status_code >= 400:
                return []
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return []
        return [
            {"title": item.get("Name", ""), "year": item.get("ProductionYear"), "source": "jellyfin"}
            for item in payload.get("Items", [])
            if isinstance(item, dict) and item.get("Name")
        ]

    async def _tmdb(self, client: httpx.AsyncClient, title: str, kind: str, year: str | None) -> list[dict[str, Any]]:
        endpoint = "movie" if kind == "film" else "tv"
        params = {"api_key": TMDB_API_KEY, "query": title, "language": "fr-FR"}
        if year and kind == "film":
            params["year"] = year
        try:
            response = await client.get(f"{TMDB_API_URL}/{endpoint}", params=params)
            if response.status_code >= 400:
                return []
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return []
        items = payload.get("results", []) if isinstance(payload, dict) else []
        return [
            {
                "title": item.get("title") or item.get("name", ""),
                "year": str((item.get("release_date") or item.get("first_air_date") or "")[:4]) or None,
                "source": "tmdb",
            }
            for item in items
            if isinstance(item, dict) and (item.get("title") or item.get("name"))
        ]
