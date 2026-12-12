import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torrent_panel.services import metadata as metadata_service  # noqa: E402
from torrent_panel.services.metadata import MediaMetadataResolver  # noqa: E402


class MetadataConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_providers_run_concurrently_when_both_keys_configured(self):
        resolver = MediaMetadataResolver()
        state = {"active": 0, "max_active": 0, "jellyfin_calls": 0, "tmdb_calls": 0}

        async def fake_jellyfin(client, title, kind):
            state["jellyfin_calls"] += 1
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            try:
                await asyncio.sleep(0.05)
                return [{"title": "Dune", "year": 2021, "source": "jellyfin"}]
            finally:
                state["active"] -= 1

        async def fake_tmdb(client, title, kind, year):
            state["tmdb_calls"] += 1
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            try:
                await asyncio.sleep(0.05)
                return [{"title": "Dune", "year": "2021", "source": "tmdb"}]
            finally:
                state["active"] -= 1

        resolver._jellyfin = fake_jellyfin
        resolver._tmdb = fake_tmdb

        with (
            mock.patch.object(metadata_service, "JELLYFIN_API_KEY", "configured"),
            mock.patch.object(metadata_service, "TMDB_API_KEY", "configured"),
        ):
            result = await resolver._resolve_uncached("Dune", "film", "2021")

        self.assertEqual(state["jellyfin_calls"], 1)
        self.assertEqual(state["tmdb_calls"], 1)
        self.assertEqual(state["max_active"], 2)
        self.assertEqual(result["source"], "jellyfin")

    async def test_candidate_order_preserved_jellyfin_first(self):
        resolver = MediaMetadataResolver()

        async def fake_jellyfin(client, title, kind):
            # Finish after TMDB to prove gather preserves argument order,
            # not completion order.
            await asyncio.sleep(0.05)
            return [{"title": "The Office", "year": 2005, "source": "jellyfin"}]

        async def fake_tmdb(client, title, kind, year):
            return [{"title": "Office", "year": 1995, "source": "tmdb"}]

        resolver._jellyfin = fake_jellyfin
        resolver._tmdb = fake_tmdb

        with (
            mock.patch.object(metadata_service, "JELLYFIN_API_KEY", "configured"),
            mock.patch.object(metadata_service, "TMDB_API_KEY", "configured"),
        ):
            result = await resolver._resolve_uncached("The Office", "series", None)

        # Both candidates score 1.0; the stable Jellyfin-first order wins.
        self.assertEqual(result["source"], "jellyfin")
        self.assertEqual(result["title"], "The Office")

    async def test_concurrent_resolve_same_key_coalesced(self):
        resolver = MediaMetadataResolver()
        calls = {"count": 0}

        async def fake_resolve_uncached(title, kind, year):
            calls["count"] += 1
            await asyncio.sleep(0.05)
            return {"status": "resolved", "confidence": "certain", "title": "Dune", "year": "2021", "source": "jellyfin"}

        resolver._resolve_uncached = fake_resolve_uncached

        first, second = await asyncio.gather(
            resolver.resolve("Dune", "film", "2021"),
            resolver.resolve(" DUNE ", "film", "2021"),
        )

        self.assertEqual(calls["count"], 1)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        self.assertEqual(resolver._inflight, {})

        # Cached: a follow-up call does not re-resolve.
        third = await resolver.resolve("Dune", "film", "2021")
        self.assertEqual(third, first)
        self.assertEqual(calls["count"], 1)

    async def test_concurrent_resolve_different_keys_not_coalesced(self):
        resolver = MediaMetadataResolver()
        calls = {"count": 0}

        async def fake_resolve_uncached(title, kind, year):
            calls["count"] += 1
            await asyncio.sleep(0.05)
            return {"status": "resolved", "confidence": "certain", "title": title, "year": year, "source": "jellyfin"}

        resolver._resolve_uncached = fake_resolve_uncached

        first, second = await asyncio.gather(
            resolver.resolve("Dune", "film", "2021"),
            resolver.resolve("Dune", "film", "1984"),
        )

        self.assertEqual(calls["count"], 2)
        self.assertEqual(first["year"], "2021")
        self.assertEqual(second["year"], "1984")
        self.assertEqual(resolver._inflight, {})

    async def test_failed_resolve_raises_not_cached_and_retries(self):
        resolver = MediaMetadataResolver()
        calls = {"count": 0}

        async def fake_resolve_uncached(title, kind, year):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("boom")
            return {"status": "resolved", "confidence": "certain", "title": "Dune", "year": "2021", "source": "jellyfin"}

        resolver._resolve_uncached = fake_resolve_uncached

        with self.assertRaises(RuntimeError):
            await resolver.resolve("Dune", "film", "2021")

        self.assertEqual(calls["count"], 1)
        self.assertNotIn(("film", "dune", "2021"), resolver._cache)
        self.assertEqual(resolver._inflight, {})

        result = await resolver.resolve("Dune", "film", "2021")
        self.assertEqual(calls["count"], 2)
        self.assertEqual(result["title"], "Dune")
        self.assertEqual(resolver._inflight, {})

    async def test_cancelled_waiter_does_not_cancel_shared_resolution(self):
        resolver = MediaMetadataResolver()
        calls = {"count": 0}

        async def fake_resolve_uncached(title, kind, year):
            calls["count"] += 1
            await asyncio.sleep(0.05)
            return {"status": "resolved", "confidence": "certain", "title": "Dune", "year": "2021", "source": "jellyfin"}

        resolver._resolve_uncached = fake_resolve_uncached

        cancelled = asyncio.create_task(resolver.resolve("Dune", "film", "2021"))
        survivor = asyncio.create_task(resolver.resolve("Dune", "film", "2021"))
        await asyncio.sleep(0.01)
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled

        result = await survivor
        self.assertEqual(result["title"], "Dune")
        self.assertEqual(calls["count"], 1)
        self.assertEqual(resolver._inflight, {})
