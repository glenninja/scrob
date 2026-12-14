import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from models.episode_order import ShowEpisodePosition
from routers.media import _attach_episode_order_fields


def _pos(sid, canon_season, canon_episode, display_season, display_episode, order_key="tvdb:dvd"):
    return ShowEpisodePosition(
        series_tmdb_id=sid, order_key=order_key,
        display_season=display_season, display_episode=display_episode,
        tmdb_episode_id=1,
        tmdb_season_number=canon_season, tmdb_episode_number=canon_episode,
    )


class AttachEpisodeOrderFieldsTests(unittest.TestCase):
    """#174: every surface renders a show's episodes in the ordering the user
    picked for it - _attach_episode_order_fields attaches the order key plus
    display_season_number/display_episode_number from ShowEpisodePosition."""

    def test_episode_gets_display_position(self) -> None:
        item = {"type": "episode", "show_tmdb_id": 100, "season_number": 4, "episode_number": 12}
        _attach_episode_order_fields(
            item, {100: "tvdb:dvd"}, {(100, 4, 12): _pos(100, 4, 12, 3, 8)},
        )
        self.assertEqual(item["show_episode_order"], "tvdb:dvd")
        self.assertEqual(item["display_season_number"], 3)
        self.assertEqual(item["display_episode_number"], 8)

    def test_tvdb_sourced_episode_never_gets_a_translated_position(self) -> None:
        item = {
            "type": "episode", "show_tmdb_id": 100,
            "season_number": 4, "episode_number": 12, "tvdb_sourced": True,
        }
        _attach_episode_order_fields(
            item, {100: "tvdb:dvd"}, {(100, 4, 12): _pos(100, 4, 12, 9, 99)},
        )
        self.assertEqual(item["show_episode_order"], "tvdb:dvd")
        self.assertNotIn("display_season_number", item)
        self.assertNotIn("display_episode_number", item)

    def test_episode_with_no_positions_only_sets_key(self) -> None:
        item = {"type": "episode", "show_tmdb_id": 100, "season_number": 4, "episode_number": 12}
        _attach_episode_order_fields(item, {100: "tmdb:group:abc"}, {})
        self.assertEqual(item["show_episode_order"], "tmdb:group:abc")
        self.assertNotIn("display_season_number", item)

    def test_aired_key_is_a_noop(self) -> None:
        item = {"type": "episode", "show_tmdb_id": 100, "season_number": 4, "episode_number": 12}
        _attach_episode_order_fields(
            item, {100: "tmdb:aired"}, {(100, 4, 12): _pos(100, 4, 12, 3, 8)},
        )
        self.assertNotIn("show_episode_order", item)
        self.assertNotIn("display_season_number", item)

    def test_episode_with_no_key_is_a_noop(self) -> None:
        item = {"type": "episode", "show_tmdb_id": 100, "season_number": 4, "episode_number": 12}
        _attach_episode_order_fields(item, {}, {})
        self.assertNotIn("show_episode_order", item)

    def test_season_list_item_picks_lowest_episode_numbers_display_season(self) -> None:
        item = {"type": "series", "tmdb_id": 100, "season_number": 4}
        _attach_episode_order_fields(item, {100: "tvdb:dvd"}, {
            (100, 4, 5): _pos(100, 4, 5, 3, 1),
            (100, 4, 1): _pos(100, 4, 1, 3, 9),
            (100, 5, 1): _pos(100, 5, 1, 4, 1),
        })
        self.assertEqual(item["show_episode_order"], "tvdb:dvd")
        # Lowest canonical episode in season 4 is episode 1 -> display season 3.
        self.assertEqual(item["display_season_number"], 3)
        self.assertNotIn("display_episode_number", item)

    def test_whole_show_item_sets_key_without_season_fields(self) -> None:
        item = {"type": "series", "tmdb_id": 100}
        _attach_episode_order_fields(item, {100: "tvdb:dvd"}, {(100, 4, 12): _pos(100, 4, 12, 3, 8)})
        self.assertEqual(item["show_episode_order"], "tvdb:dvd")
        self.assertNotIn("display_season_number", item)

    def test_movie_item_is_a_noop(self) -> None:
        item = {"type": "movie", "tmdb_id": 550}
        _attach_episode_order_fields(item, {550: "tvdb:dvd"}, {})
        self.assertNotIn("show_episode_order", item)


class _FakeExecResult:
    def all(self):
        return []

    def scalars(self):
        return self

    def first(self):
        return None








if __name__ == "__main__":
    unittest.main()


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


