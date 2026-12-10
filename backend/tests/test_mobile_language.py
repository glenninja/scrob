"""Scrob Mobile – the backend's texts in English (core/mobile_i18n.py and the mobile routers). Fork-owned file.

The Swedish texts are tested in each router's own test file; here the English ones are.
"""
import asyncio
import base64
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException

from core.mobile_i18n import both, is_bilingual, language_of, localize, pick, resolve
from routers import mobile_push as p
from routers import mobile_trailer_files as tf
from routers.mobile_explore import (
    TEXT_FIELDS, localize_cards, rating_text, reason_for, saved_in_one_language, seed_reason, signal_reason, similar_to,
)
from routers.mobile_for_you import (
    GENRE_CHOICES, extent, facts, genre_choice_name, genre_names, next_change, possessive, themes,
)
from routers.mobile_home import _settings_out, new_from_radarr, new_from_sonarr
from routers.mobile_requests import Arr, _require_can_request
from routers.mobile_shelf import episode_text, merge_rows, window

NOW = datetime(2026, 12, 7, 20, 0)
DUNE2 = {
    "id": 693134,
    "original_language": "en",
    "keywords": {"keywords": [{"name": "based on novel or book"}, {"name": "desert planet"}, {"name": "revenge"},
                              {"name": "prophecy"}]},
    "credits": {"crew": [{"job": "Novel", "name": "Frank Herbert"}]},
}
PARTS = [{"id": 438631, "release_date": "2021-09-15"}, {"id": 693134, "release_date": "2024-02-27"}, {"id": 1170608}]


def _settings(lang):
    return SimpleNamespace(preferences={"mobile": {"language": lang}})


class HelperTests(unittest.TestCase):
    def test_language_of(self):
        self.assertEqual(language_of(None), "sv")
        self.assertEqual(language_of({"language": "en"}), "en")
        self.assertEqual(language_of({"language": "de"}), "sv")

    def test_both_resolve_localize(self):
        v = both(lambda n, lang="sv": pick(lang, f"{n} säsonger", f"{n} seasons"), 2)
        self.assertEqual(v, {"sv": "2 säsonger", "en": "2 seasons"})
        self.assertTrue(is_bilingual(v))
        self.assertEqual(resolve(v, "en"), "2 seasons")
        self.assertEqual(resolve("bara svenska", "en"), "bara svenska")
        self.assertEqual(localize({"reason": v, "title": "X"}, "sv", ("reason",)), {"reason": "2 säsonger", "title": "X"})


class ForYouTests(unittest.TestCase):
    def test_facts(self):
        self.assertEqual(facts(DUNE2, "movie", PARTS, "en"), ["Based on Frank Herbert's novel", "Part 2 of 3"])
        self.assertEqual(facts({"original_language": "ko"}, "movie", lang="en"), ["In Korean"])
        d = {"original_language": "da", "keywords": {"results": [{"name": "based on true story"}]}}
        self.assertEqual(facts(d, "series", lang="en"), ["Based on a true story", "In Danish"])
        d = {"keywords": {"keywords": [{"name": "based on video game"}]}}
        self.assertEqual(facts(d, "movie", lang="en"), ["Based on a video game"])

    def test_possessive(self):
        self.assertEqual(possessive("Charles Dickens"), "Charles Dickens'")

    def test_themes_are_tmdbs_keywords_with_capitals_where_needed(self):
        self.assertEqual(themes(DUNE2, "en"), ["desert planet", "revenge", "prophecy"])
        d = {"keywords": {"keywords": [{"name": "outer space"}, {"name": "space"}, {"name": "new york city"},
                                       {"name": "world war ii"}, {"name": "sandworm"}]}}
        self.assertEqual(themes(d, "en"), ["space", "New York", "World War II"])

    def test_extent_and_genres(self):
        self.assertEqual(extent({"number_of_seasons": 1}, "series", "en"), "1 season")
        self.assertEqual(extent({"number_of_seasons": 2}, "series", "en"), "2 seasons")
        self.assertEqual(extent({"runtime": 166}, "movie", "en"), "2 h 46 min")
        self.assertEqual(genre_names([878, 12, 18], lang="en"), ["Sci-fi", "Adventure"])
        self.assertEqual(genre_choice_name("horror", "en"), "Horror")
        self.assertEqual(genre_choice_name("horror"), "Skräck")

    def test_next_change(self):
        self.assertEqual(next_change("day", date(2026, 12, 7), "en"), "tomorrow")
        self.assertEqual(next_change("week", date(2026, 12, 9), "en"), "on Monday")
        self.assertEqual(next_change("biweek", date(2026, 12, 14), "en"), "Monday 28 Dec")


class ExploreTests(unittest.TestCase):
    TODAY = date(2026, 12, 10)

    def test_reason_for(self):
        self.assertEqual(reason_for({"type": "movie", "date": "2026-12-16"}, self.TODAY, "en"), "Premieres 16 Dec")
        self.assertEqual(reason_for({"type": "series", "date": "2026-11-20"}, self.TODAY, "en"), "New series, popular right now")
        self.assertEqual(reason_for({"type": "movie", "date": "2026-11-20"}, self.TODAY, "en"), "New movie, popular right now")
        self.assertEqual(reason_for({"type": "movie", "date": "2020-01-01"}, self.TODAY, "en"), "Popular right now")

    def test_seed_and_signal_reasons(self):
        self.assertEqual(rating_text(7.5, "en"), "7.5")
        self.assertEqual(seed_reason("Andor", 9, 2, "en"), "Because you gave Andor season 2 9")
        self.assertEqual(seed_reason("Andor", 7.5, None), "Eftersom du gav Andor 7,5")
        self.assertEqual(signal_reason("Dune", "request", "en"), "Because you requested Dune")
        self.assertEqual(signal_reason("Dune", "watchlist", "en"), "Because you added Dune to your watchlist")
        self.assertEqual(signal_reason("Dune", "watchlist"), "Eftersom du lade Dune i Att se")
        self.assertEqual(similar_to("Dune", "en"), "Similar to Dune")

    def test_saved_cards_are_resolved_per_language(self):
        card = {"type": "movie", "tmdb_id": 1, "reason": both(signal_reason, "Dune", "request"),
                "facts": both(facts, {"original_language": "ko"}, "movie"), "extent": None}
        self.assertEqual(localize_cards([card], "en")[0]["reason"], "Because you requested Dune")
        self.assertEqual(localize_cards([card], "sv")[0]["facts"], ["På koreanska"])
        self.assertFalse(saved_in_one_language([card]))
        self.assertTrue(saved_in_one_language([{"reason": "Populär just nu"}]))
        self.assertIn("similar_to", TEXT_FIELDS)


class HomeTests(unittest.TestCase):
    def test_new_texts(self):
        def ep(s, a):
            return {"id": a, "seasonNumber": s, "episodeNumber": a, "airDateUtc": "2026-12-06T20:00:00Z", "monitored": True,
                    "series": {"title": "S", "tmdbId": 100, "tvdbId": 9}}
        self.assertEqual(new_from_sonarr([ep(2, 5)], set(), set(), None, "en")[0]["text"], "Season 2, episode 5")
        self.assertEqual(new_from_sonarr([ep(2, 5), ep(2, 6)], set(), set(), None, "en")[0]["text"], "2 new episodes")
        movies = [{"id": 1, "tmdbId": 10, "title": "A", "year": 2019, "monitored": True, "hasFile": True,
                   "digitalRelease": "2026-12-01T00:00:00Z"}]
        out = new_from_radarr(movies, set(), set(), None, NOW - timedelta(days=14), NOW, "en")
        self.assertEqual(out[0]["text"], "Movie from 2019")

    def test_settings_genres_in_my_language(self):
        out = _settings_out({"language": "en"})
        self.assertEqual(out["language"], "en")
        self.assertEqual({g["id"]: g["name"] for g in out["genres"]}["adventure"], "Adventure")
        self.assertEqual(len(out["genres"]), len(GENRE_CHOICES))
        self.assertEqual({g["id"]: g["name"] for g in _settings_out({})["genres"]}["adventure"], "Äventyr")


class ShelfTests(unittest.TestCase):
    def test_episode_text(self):
        self.assertEqual(episode_text(2, [3], "en"), "Season 2, episode 3")
        self.assertEqual(episode_text(2, [8, 5, 6, 7], "en"), "Season 2, episodes 5–8")
        self.assertEqual(episode_text(1, [1, 3, 4], "en"), "Season 1, episodes 1, 3 and 4")
        self.assertEqual(episode_text(None, [1, 3], "en"), "episodes 1 and 3")

    def test_merge_rows(self):
        events = [{"type": "episode", "show_id": 1, "season": 2, "episode": e, "time": "20.00"} for e in (8, 7)]
        self.assertEqual(merge_rows(events, "en")[0]["text"], "Season 2, episodes 7–8")

    def test_bad_date(self):
        with self.assertRaises(HTTPException) as e:
            window("x", date(2026, 12, 6), "en")
        self.assertEqual(e.exception.detail, "until must be YYYY-MM-DD")


class RequestTests(unittest.TestCase):
    def test_only_admin_message_in_my_language(self):
        arr = Arr("Radarr", "http://r", "k", None, None, origin=object())
        user = SimpleNamespace(is_admin=False)
        for lang, text in (("en", "Only the admin can request via the server's Radarr and Sonarr"),
                           ("sv", "Bara administratören kan begära via serverns Radarr och Sonarr")):
            with self.assertRaises(HTTPException) as e:
                _require_can_request(user, arr, _settings(lang))
            self.assertEqual(e.exception.detail, text)


class PushTests(unittest.TestCase):
    def test_notification_text(self):
        h = p.parse_hook("movie", {"eventType": "Download", "movie": {"title": "Dune", "tmdbId": 438631}})
        self.assertEqual(p.notification_text(h, "en")["body"], "The movie has downloaded and is ready to watch.")
        body = {"eventType": "Download", "series": {"title": "Andor", "tmdbId": 83867},
                "episodes": [{"seasonNumber": 2, "episodeNumber": 3}]}
        self.assertEqual(p.notification_text(p.parse_hook("series", body), "en")["body"], "S02E03 has downloaded.")
        body["episodes"].append({"seasonNumber": 2, "episodeNumber": 4})
        self.assertEqual(p.notification_text(p.parse_hook("series", body), "en")["body"], "2 new episodes have downloaded.")
        body["episodes"] = []
        self.assertEqual(p.notification_text(p.parse_hook("series", body), "en")["body"], "Something new has downloaded.")

    def test_diagnostics_in_my_language(self):
        receiver = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        device = {"endpoint": "https://push.example/abc", "keys": {
            "p256dh": base64.urlsafe_b64encode(receiver).rstrip(b"=").decode(),
            "auth": base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode()}}

        async def run(lang):
            transport = httpx.MockTransport(lambda r: httpx.Response(410))
            async with httpx.AsyncClient(transport=transport) as k:
                return await p.send_to(device, p.new_vapid(), {"title": "x"}, k, lang)

        self.assertEqual(asyncio.run(run("en")), (None, "push.example: 410, the device no longer exists"))
        self.assertEqual(asyncio.run(run("sv")), (None, "push.example: 410, enheten finns inte längre"))

    def test_no_devices(self):
        class Db:
            async def commit(self):
                pass
        ok, responses = asyncio.run(p.send_all(Db(), _settings("en"), {}))
        self.assertEqual((ok, responses), (0, ["no devices are registered"]))


class TrailerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (tf.FOLDER, tf.YTDLP)
        tf.FOLDER = Path(self.tmp.name)
        tf.YTDLP = "/does/not/exist/yt-dlp"
        for s in (tf._current, tf._in_progress, tf._failed, tf._title_keys, tf._names, tf._errors):
            s.clear()

    def tearDown(self):
        tf.FOLDER, tf.YTDLP = self.old
        tf._current.clear()
        self.tmp.cleanup()

    def test_names_and_errors_in_my_language(self):
        tf.prepare(["aaaaaaaaaaa", "bbbbbbbbbbb"], {"aaaaaaaaaaa": {"sv": "Utvalt · A", "en": "Featured · A"},
                                                    "bbbbbbbbbbb": "För dig · B"})
        tf._failed["aaaaaaaaaaa"] = tf._failed["bbbbbbbbbbb"] = 1e18
        tf._errors["aaaaaaaaaaa"] = tf.TOO_LONG
        tf._errors["bbbbbbbbbbb"] = "kod 1"
        en = {r["key"]: r for r in tf.status("en")["trailers"]}
        self.assertEqual((en["aaaaaaaaaaa"]["name"], en["aaaaaaaaaaa"]["error"]), ("Featured · A", "took too long"))
        self.assertEqual((en["bbbbbbbbbbb"]["name"], en["bbbbbbbbbbb"]["error"]), ("För dig · B", "code 1"))
        sv = {r["key"]: r for r in tf.status()["trailers"]}
        self.assertEqual((sv["aaaaaaaaaaa"]["name"], sv["aaaaaaaaaaa"]["error"]), ("Utvalt · A", "tog för lång tid"))


if __name__ == "__main__":
    unittest.main()
