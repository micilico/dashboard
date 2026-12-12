import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.qbittorrent import QBittorrentClient, QbitConfig, QbitError  # noqa: E402
from torrent_panel.services import metadata as metadata_service  # noqa: E402
from torrent_panel.services.metadata import MediaMetadataResolver  # noqa: E402
from torrent_panel.services.request_stats import (  # noqa: E402
    current_snapshot,
    record_qbit_request,
    record_rclone_coalesced,
    record_rclone_request,
    request_stats_scope,
)

EMPTY_SNAPSHOT = {"qbit": {}, "rclone": {}, "rcloneCoalescedCalls": 0, "rcloneFollowerWaitSeconds": 0.0}


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text="Ok."):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class _FakeHTTPClient:
    """Minimal stand-in for the httpx client used by QBittorrentClient."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        self.posts = []

    async def request(self, method, path, params=None, data=None):
        self.requests.append((method, path, params, data))
        await asyncio.sleep(0.02)
        if not self._responses:
            raise AssertionError("no fake qBittorrent response left")
        return self._responses.pop(0)

    async def post(self, path, data=None):
        self.posts.append((path, data))
        return _FakeResponse(status_code=200, text="Ok.")

    async def aclose(self):
        return None


class RequestStatsScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_scope_record_is_noop(self):
        record_qbit_request("/api/v2/torrents/files", 0.5)
        record_rclone_request("/mediaops/list", 0.5)
        record_rclone_coalesced()

        snapshot = current_snapshot()
        self.assertEqual(snapshot, EMPTY_SNAPSHOT)

        # Mutating a returned snapshot must not leak into the next one.
        snapshot["qbit"]["/api/v2/torrents/files"] = {"calls": 99, "durationSeconds": 99.0}
        snapshot["rcloneCoalescedCalls"] = 99
        self.assertEqual(current_snapshot(), EMPTY_SNAPSHOT)

    async def test_scope_snapshot_counts_durations_and_rounding(self):
        with request_stats_scope() as scope:
            record_qbit_request("/api/v2/torrents/files", 0.1)
            record_qbit_request("/api/v2/torrents/files", 0.223456789)
            record_rclone_request("/mediaops/list", 0.25)
            record_rclone_coalesced()
            record_rclone_coalesced()
            snapshot = scope.snapshot()

        self.assertEqual(
            snapshot["qbit"]["/api/v2/torrents/files"],
            {"calls": 2, "durationSeconds": round(0.1 + 0.223456789, 6)},
        )
        self.assertEqual(snapshot["rclone"]["/mediaops/list"], {"calls": 1, "durationSeconds": 0.25})
        self.assertEqual(snapshot["rcloneCoalescedCalls"], 2)
        # Scope exited: back to the empty-shaped snapshot.
        self.assertEqual(current_snapshot(), EMPTY_SNAPSHOT)

    async def test_nested_scope_replaces_outer(self):
        with request_stats_scope() as outer:
            record_qbit_request("/outer", 1.0)
            with request_stats_scope() as inner:
                record_qbit_request("/inner", 2.0)
                self.assertEqual(set(current_snapshot()["qbit"]), {"/inner"})
            # Inner exited: outer is current again, inner records stay inner.
            record_qbit_request("/outer", 0.5)
            outer_snapshot = outer.snapshot()
            inner_snapshot = inner.snapshot()

        self.assertEqual(outer_snapshot["qbit"], {"/outer": {"calls": 2, "durationSeconds": 1.5}})
        self.assertEqual(inner_snapshot["qbit"], {"/inner": {"calls": 1, "durationSeconds": 2.0}})

    async def test_concurrent_tasks_have_isolated_scopes(self):
        async def worker(endpoint, duration, rounds, delay, coalesced):
            with request_stats_scope() as scope:
                for _ in range(rounds):
                    record_qbit_request(endpoint, duration)
                    await asyncio.sleep(delay)
                record_rclone_request("/mediaops/list", duration * 10)
                for _ in range(coalesced):
                    record_rclone_coalesced()
                await asyncio.sleep(0)
                return scope.snapshot()

        first, second = await asyncio.gather(
            worker("/api/v2/torrents/files", 0.1, rounds=2, delay=0.02, coalesced=1),
            worker("/api/v2/torrents/info", 0.3, rounds=1, delay=0.01, coalesced=0),
        )

        self.assertEqual(first["qbit"], {"/api/v2/torrents/files": {"calls": 2, "durationSeconds": 0.2}})
        self.assertEqual(first["rclone"], {"/mediaops/list": {"calls": 1, "durationSeconds": 1.0}})
        self.assertEqual(first["rcloneCoalescedCalls"], 1)

        self.assertEqual(second["qbit"], {"/api/v2/torrents/info": {"calls": 1, "durationSeconds": 0.3}})
        self.assertEqual(second["rclone"], {"/mediaops/list": {"calls": 1, "durationSeconds": 3.0}})
        self.assertEqual(second["rcloneCoalescedCalls"], 0)


class QBittorrentRequestStatsTests(unittest.IsolatedAsyncioTestCase):
    def _make_client(self, responses):
        client = QBittorrentClient(QbitConfig(url="http://127.0.0.1:1", username="u", password="p"))
        original_http_client = client._client
        fake_http_client = _FakeHTTPClient(responses)
        client._client = fake_http_client
        client._authenticated = True
        return client, original_http_client, fake_http_client

    async def _close_client(self, client, original_http_client):
        client._client = original_http_client
        await client.close()

    async def test_request_records_one_call_with_path_key(self):
        client, original_http_client, fake_http_client = self._make_client([_FakeResponse(200)])
        try:
            with request_stats_scope() as scope:
                response = await client._request(
                    "GET", "/api/v2/torrents/files", params={"hash": "secret-hash"}
                )
                snapshot = scope.snapshot()
        finally:
            await self._close_client(client, original_http_client)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(fake_http_client.requests[0][1], "/api/v2/torrents/files")
        self.assertEqual(set(snapshot["qbit"]), {"/api/v2/torrents/files"})
        entry = snapshot["qbit"]["/api/v2/torrents/files"]
        self.assertEqual(entry["calls"], 1)
        self.assertGreaterEqual(entry["durationSeconds"], 0.015)
        self.assertNotIn("secret-hash", str(snapshot))

    async def test_auth_retry_counts_exactly_one_logical_call(self):
        client, original_http_client, fake_http_client = self._make_client(
            [_FakeResponse(401, text="Unauthorized"), _FakeResponse(200)]
        )
        try:
            with request_stats_scope() as scope:
                response = await client._request("GET", "/api/v2/torrents/files")
                snapshot = scope.snapshot()
        finally:
            await self._close_client(client, original_http_client)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(fake_http_client.requests), 2)
        self.assertEqual(len(fake_http_client.posts), 1)
        entry = snapshot["qbit"]["/api/v2/torrents/files"]
        self.assertEqual(entry["calls"], 1)
        self.assertGreaterEqual(entry["durationSeconds"], 0.03)

    async def test_failed_request_is_still_recorded(self):
        client, original_http_client, _fake_http_client = self._make_client([_FakeResponse(500)])
        try:
            with request_stats_scope() as scope:
                with self.assertRaises(QbitError):
                    await client._request("GET", "/api/v2/torrents/info")
                snapshot = scope.snapshot()
        finally:
            await self._close_client(client, original_http_client)

        entry = snapshot["qbit"]["/api/v2/torrents/info"]
        self.assertEqual(entry["calls"], 1)
        self.assertGreaterEqual(entry["durationSeconds"], 0.015)


class MetadataOutcomeTests(unittest.IsolatedAsyncioTestCase):
    def _make_resolver(self, jellyfin_delay=0.05, tmdb_delay=0.03):
        resolver = MediaMetadataResolver()
        calls = {"jellyfin": 0, "tmdb": 0}

        async def fake_jellyfin(client, title, kind):
            calls["jellyfin"] += 1
            await asyncio.sleep(jellyfin_delay)
            return [{"title": "Dune", "year": 2021, "source": "jellyfin"}]

        async def fake_tmdb(client, title, kind, year):
            calls["tmdb"] += 1
            await asyncio.sleep(tmdb_delay)
            return [{"title": "Dune", "year": "2021", "source": "tmdb"}]

        resolver._jellyfin = fake_jellyfin
        resolver._tmdb = fake_tmdb
        return resolver, calls

    def _configured(self):
        return (
            mock.patch.object(metadata_service, "JELLYFIN_API_KEY", "configured"),
            mock.patch.object(metadata_service, "TMDB_API_KEY", "configured"),
        )

    async def test_miss_hit_peek_and_resolve_shape(self):
        resolver, calls = self._make_resolver()
        jellyfin_patch, tmdb_patch = self._configured()

        self.assertFalse(resolver.peek_cache_outcome("Dune", "film", "2021"))

        with jellyfin_patch, tmdb_patch:
            result, outcome = await resolver.resolve_with_outcome("Dune", "film", "2021")

            self.assertEqual(outcome["cache"], "miss")
            self.assertGreaterEqual(outcome["jellyfinSeconds"], 0.04)
            self.assertLess(outcome["jellyfinSeconds"], 0.5)
            self.assertGreaterEqual(outcome["tmdbSeconds"], 0.025)
            self.assertLess(outcome["tmdbSeconds"], 0.5)
            self.assertLess(outcome["semaphoreWaitSeconds"], 0.05)
            self.assertEqual(set(result), {"status", "confidence", "title", "year", "source"})
            self.assertEqual(result["title"], "Dune")
            self.assertEqual(result["source"], "jellyfin")

            self.assertTrue(resolver.peek_cache_outcome("Dune", "film", "2021"))
            # Key construction matches resolve() exactly (case/space-insensitive).
            self.assertTrue(resolver.peek_cache_outcome(" DUNE ", "film", "2021"))
            self.assertFalse(resolver.peek_cache_outcome("Dune", "film", "1984"))

            hit_result, hit_outcome = await resolver.resolve_with_outcome("Dune", "film", "2021")
            self.assertEqual(
                hit_outcome,
                {
                    "cache": "hit",
                    "semaphoreWaitSeconds": 0.0,
                    "jellyfinSeconds": None,
                    "tmdbSeconds": None,
                },
            )
            self.assertEqual(hit_result, result)
            self.assertEqual(calls, {"jellyfin": 1, "tmdb": 1})

            # resolve() returns only the plain dict, with no outcome keys.
            plain = await resolver.resolve("Dune", "film", "2021")
            self.assertEqual(plain, result)
            self.assertEqual(set(plain), {"status", "confidence", "title", "year", "source"})
            for outcome_key in ("cache", "semaphoreWaitSeconds", "jellyfinSeconds", "tmdbSeconds"):
                self.assertNotIn(outcome_key, plain)
            self.assertEqual(calls, {"jellyfin": 1, "tmdb": 1})

    async def test_concurrent_duplicate_is_one_miss_one_inflight(self):
        resolver, calls = self._make_resolver()
        jellyfin_patch, tmdb_patch = self._configured()

        with jellyfin_patch, tmdb_patch:
            (first_result, first_outcome), (second_result, second_outcome) = await asyncio.gather(
                resolver.resolve_with_outcome("Dune", "film", "2021"),
                resolver.resolve_with_outcome("Dune", "film", "2021"),
            )

        self.assertEqual(
            sorted([first_outcome["cache"], second_outcome["cache"]]),
            ["inflight", "miss"],
        )
        self.assertEqual(first_result, second_result)
        self.assertIsNot(first_result, second_result)
        self.assertEqual(calls, {"jellyfin": 1, "tmdb": 1})
        # The follower outcome carries no endpoint/semaphore timing of its own.
        inflight_outcome = first_outcome if first_outcome["cache"] == "inflight" else second_outcome
        self.assertEqual(
            inflight_outcome,
            {
                "cache": "inflight",
                "semaphoreWaitSeconds": 0.0,
                "jellyfinSeconds": None,
                "tmdbSeconds": None,
            },
        )
        self.assertTrue(resolver.peek_cache_outcome("Dune", "film", "2021"))
        self.assertEqual(resolver._inflight, {})

    async def test_exception_propagates_and_nothing_is_cached(self):
        resolver, calls = self._make_resolver()

        async def failing_jellyfin(client, title, kind):
            calls["jellyfin"] += 1
            raise RuntimeError("boom")

        resolver._jellyfin = failing_jellyfin
        jellyfin_patch, tmdb_patch = self._configured()

        with jellyfin_patch, tmdb_patch:
            with self.assertRaises(RuntimeError):
                await resolver.resolve_with_outcome("Dune", "film", "2021")

        self.assertFalse(resolver.peek_cache_outcome("Dune", "film", "2021"))
        self.assertEqual(resolver._inflight, {})


if __name__ == "__main__":
    unittest.main()
