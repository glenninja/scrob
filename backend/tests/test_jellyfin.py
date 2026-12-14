import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx

from core import jellyfin


_REAL_ASYNC_CLIENT = httpx.AsyncClient


class JellyfinEpisodeQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_episodes_excludes_virtual_missing_episodes(self) -> None:
        requested_params: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/Users/user-id/Items")
            requested_params.update(request.url.params)
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

        transport = httpx.MockTransport(handler)
        with patch.object(
            jellyfin.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: _REAL_ASYNC_CLIENT(transport=transport, **kwargs),
        ):
            episodes = await jellyfin.get_episodes(
                "library-id", "http://jellyfin.local", "token", "user-id"
            )

        self.assertEqual(episodes, [])
        self.assertEqual(requested_params["IncludeItemTypes"], "Episode")
        self.assertEqual(requested_params["ExcludeLocationTypes"], "Virtual")
        self.assertEqual(requested_params["IsMissing"], "false")
        # Jellyfin omits DateCreated unless it is asked for, and without it
        # every collected episode falls back to its Scrob insert time.
        self.assertIn("DateCreated", requested_params["Fields"])


class JellyfinMovieQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_movies_requests_the_library_add_date(self) -> None:
        requested_params: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            requested_params.update(request.url.params)
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

        transport = httpx.MockTransport(handler)
        with patch.object(
            jellyfin.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: _REAL_ASYNC_CLIENT(transport=transport, **kwargs),
        ):
            movies = await jellyfin.get_movies(
                "library-id", "http://jellyfin.local", "token", "user-id"
            )

        self.assertEqual(movies, [])
        self.assertEqual(requested_params["IncludeItemTypes"], "Movie")
        self.assertIn("DateCreated", requested_params["Fields"])


class JellyfinShowQueryTests(unittest.IsolatedAsyncioTestCase):
    """Regression test for #315: get_shows fetched a single page capped at
    Limit=2000 with no pagination, unlike get_movies/get_episodes - a
    library with more than 2000 series silently dropped the rest, and every
    episode belonging to those shows was skipped too."""

    async def test_get_shows_paginates_past_the_first_page(self) -> None:
        requests: list[dict[str, str]] = []

        total = 1200

        def handler(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            requests.append(params)
            start = int(params["StartIndex"])
            page = [{"Id": f"show-{start + i}"} for i in range(min(jellyfin.PAGE_SIZE, total - start))]
            return httpx.Response(200, json={"Items": page, "TotalRecordCount": total})

        transport = httpx.MockTransport(handler)
        with patch.object(
            jellyfin.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: _REAL_ASYNC_CLIENT(transport=transport, **kwargs),
        ):
            shows = await jellyfin.get_shows(
                "library-id", "http://jellyfin.local", "token", "user-id"
            )

        self.assertEqual(len(shows), 1200)
        step = jellyfin.PAGE_SIZE
        self.assertEqual([r["StartIndex"] for r in requests], [str(i) for i in range(0, total, step)])
        self.assertEqual(requests[0]["IncludeItemTypes"], "Series")


class JellyfinTimeoutRetryTests(unittest.IsolatedAsyncioTestCase):
    """#533: one slow page used to abort the whole pull with a ReadTimeout."""

    async def _run(self, fail_times: int):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] <= fail_times:
                raise httpx.ReadTimeout("slow page", request=request)
            return httpx.Response(200, json={"Items": [{"Id": "e1"}], "TotalRecordCount": 1})

        transport = httpx.MockTransport(handler)
        with patch.object(
            jellyfin.httpx, "AsyncClient",
            side_effect=lambda **kwargs: _REAL_ASYNC_CLIENT(transport=transport, **kwargs),
        ), patch.object(jellyfin.asyncio, "sleep", AsyncMock()):
            try:
                return await jellyfin.get_episodes("lib", "http://jellyfin.local", "t", "u"), calls["n"]
            except httpx.TimeoutException:
                return None, calls["n"]

    async def test_a_timed_out_page_is_retried(self) -> None:
        items, calls = await self._run(fail_times=2)
        self.assertEqual(items, [{"Id": "e1"}])
        self.assertEqual(calls, 3)

    async def test_gives_up_after_the_retries_are_used_up(self) -> None:
        items, calls = await self._run(fail_times=99)
        self.assertIsNone(items)
        self.assertEqual(calls, jellyfin.TIMEOUT_RETRIES + 1)










class MarkWatchedDatePlayedTests(unittest.IsolatedAsyncioTestCase):
    """#530: Emby 4.x answers a 500 to an ISO DatePlayed, so every watch with a
    known date failed to push to Emby while Jellyfin accepted it."""

    async def _mark(self, mark_watched, handler):
        transport = httpx.MockTransport(handler)
        with patch.object(
            jellyfin.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: _REAL_ASYNC_CLIENT(transport=transport, **kwargs),
        ):
            return await mark_watched(
                "http://server.local", "token", "user-id", "item-id",
                played_at=datetime(2026, 10, 30, 9, 5, 7),
            )

    async def test_jellyfin_sends_iso_date_played(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.params.get("DatePlayed"))
            return httpx.Response(200, json={})

        self.assertTrue(await self._mark(jellyfin.mark_watched, handler))
        self.assertEqual(seen, ["2026-10-30T09:05:07Z"])


    async def test_retries_without_date_when_server_rejects_it(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.params.get("DatePlayed"))
            if request.url.params.get("DatePlayed"):
                return httpx.Response(500, text="not a valid DateTime")
            return httpx.Response(200, json={})

        self.assertTrue(await self._mark(jellyfin.mark_watched, handler))
        self.assertEqual(seen, ["2026-10-30T09:05:07Z", None])

    async def test_reports_failure_when_server_rejects_both_requests(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401)

        self.assertFalse(await self._mark(jellyfin.mark_watched, handler))


if __name__ == "__main__":
    unittest.main()
