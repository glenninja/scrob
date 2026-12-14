import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from types import SimpleNamespace


from core.episode_order import ORDER_AIRED, _match_tmdb_to_tvdb_episodes, _normalise_title, _titles_match, _merge_episode_media, ensure_episode_order_mapping, get_default_episode_order, get_episode_orders_for_series, reconcile_divergent_episode_media, validate_episode_order
from models.base import MediaType
from models.collection import Collection
from models.episode_order import UserShowEpisodeOrder
from models.lists import ListItem
from models.media import Media
from models.playback_progress import PlaybackProgress
from models.ratings import Rating
from models.rewatch import RewatchProgress
from models.show import Show as ShowModel
from routers.shows import _apply_order_to_show


class _EmptyResult:
    def scalars(self):
        return self

    def all(self):
        return []


class _ExistingResult(_EmptyResult):
    def __init__(self, items):
        self.items = items

    def all(self):
        return self.items


class _ScalarOneResult:
    def __init__(self, item):
        self.item = item

    def scalar_one_or_none(self):
        return self.item

    def scalars(self):
        return self

    def first(self):
        return self.item


class _RowResult:
    def __init__(self, row):
        self.row = row

    def one(self):
        return self.row


class _NestedTxn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False  # let exceptions propagate, like a real SAVEPOINT rollback


class EpisodeOrderMappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_builds_bidirectional_positions_from_external_ids_and_safe_fallback(self) -> None:
        db = AsyncMock()
        db.execute.return_value = _EmptyResult()
        db.add_all = MagicMock()

        tmdb_show = {
            "external_ids": {"tvdb_id": 389597},
            "seasons": [{"season_number": 1}],
        }
        tmdb_season = {
            "episodes": [
                {
                    "id": 5876034,
                    "season_number": 1,
                    "episode_number": 13,
                    "name": "You Aren't E-Rank, Are You?",
                    "air_date": "2025-01-04",
                },
                {
                    "id": 5876035,
                    "season_number": 1,
                    "episode_number": 14,
                    "name": "Éveil",
                    "air_date": "2025-01-11",
                },
            ]
        }
        tvdb_show = {"seasons": [{"number": 2, "type": {"type": "official"}}]}
        tvdb_episodes = [
            {
                "id": 10414110,
                "seasonNumber": 2,
                "number": 1,
                "name": "You Aren't E-Rank, Are You?",
                "aired": "2025-01-05",
            },
            {
                "id": 10414111,
                "seasonNumber": 2,
                "number": 2,
                "name": "Eveil",
                "aired": "2025-01-12",
            },
        ]

        with (
            patch("core.episode_order.tmdb.get_show", AsyncMock(return_value=tmdb_show)),
            patch("core.episode_order.tmdb.get_season", AsyncMock(return_value=tmdb_season)),
            patch(
                "core.episode_order.tmdb.get_episode_external_ids",
                AsyncMock(side_effect=[{"tvdb_id": 10414110}, {"tvdb_id": None}]),
            ),
            patch("core.episode_order.tvdb.get_series", AsyncMock(return_value=tvdb_show)),
            patch(
                "core.episode_order.tvdb.get_series_episodes",
                AsyncMock(return_value=tvdb_episodes),
            ),
        ):
            summary = await ensure_episode_order_mapping(
                db,
                127532,
                "tmdb-key",
                "tvdb-key",
            )

        self.assertEqual(
            summary,
            {"tvdb_id": 389597, "matched": 2, "tmdb_episodes": 2, "unmatched": 0},
        )
        mappings = db.add_all.call_args.args[0]
        self.assertEqual(
            [
                (
                    mapping.tmdb_season_number,
                    mapping.tmdb_episode_number,
                    mapping.tvdb_season_number,
                    mapping.tvdb_episode_number,
                    mapping.match_method,
                )
                for mapping in mappings
            ],
            [
                (1, 13, 2, 1, "external_id"),
                (1, 14, 2, 2, "title_date"),
            ],
        )

    async def test_cached_mapping_keeps_the_series_tvdb_id(self) -> None:
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([
            SimpleNamespace(tvdb_id=10414110),
        ])
        with patch(
            "core.episode_order.tmdb.get_show",
            AsyncMock(return_value={"external_ids": {"tvdb_id": 389597}}),
        ):
            summary = await ensure_episode_order_mapping(
                db,
                127532,
                "tmdb-key",
                "tvdb-key",
            )

        self.assertEqual(summary["tvdb_id"], 389597)
        self.assertEqual(summary["matched"], 1)

    async def test_force_bypasses_the_shared_tmdb_and_tvdb_caches(self) -> None:
        # Regression for: a "Refresh Metadata"/force-recompute call must not
        # silently return whatever TMDB/TVDB response is already sitting in
        # the shared cache from an unrelated request moments earlier.
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([SimpleNamespace(tvdb_id=10414110)])
        db.add_all = MagicMock()

        tmdb_show = {"external_ids": {"tvdb_id": 389597}, "seasons": [{"season_number": 1}]}
        tmdb_season = {
            "episodes": [{"id": 1, "season_number": 1, "episode_number": 1, "name": "Pilot", "air_date": "2025-01-01"}]
        }
        tvdb_show = {"seasons": [{"number": 1, "type": {"type": "official"}}]}
        tvdb_episodes = [{"id": 100, "seasonNumber": 1, "number": 1, "name": "Pilot", "aired": "2025-01-01"}]

        get_show = AsyncMock(return_value=tmdb_show)
        get_season = AsyncMock(return_value=tmdb_season)
        get_tvdb_series = AsyncMock(return_value=tvdb_show)
        get_tvdb_episodes = AsyncMock(return_value=tvdb_episodes)
        with (
            patch("core.episode_order.tmdb.get_show", get_show),
            patch("core.episode_order.tmdb.get_season", get_season),
            patch("core.episode_order.tmdb.get_episode_external_ids", AsyncMock(return_value={"tvdb_id": None})),
            patch("core.episode_order.tvdb.get_series", get_tvdb_series),
            patch("core.episode_order.tvdb.get_series_episodes", get_tvdb_episodes),
        ):
            await ensure_episode_order_mapping(db, 127532, "tmdb-key", "tvdb-key", force=True)

        self.assertIsNone(get_show.call_args.kwargs["cache_ttl"])
        self.assertIsNone(get_season.call_args.kwargs["cache_ttl"])
        self.assertIsNone(get_tvdb_series.call_args.kwargs["cache_ttl"])
        self.assertIsNone(get_tvdb_episodes.call_args.kwargs["cache_ttl"])

    async def test_tvdb_episodes_are_fetched_in_english_for_title_matching(self) -> None:
        # #351: TVDB defaults to each episode's original-language title, so an
        # anime's TVDB titles were Japanese against TMDB's English ones and
        # nothing matched.
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([SimpleNamespace(tvdb_id=10414110)])
        db.add_all = MagicMock()

        get_tvdb_episodes = AsyncMock(
            return_value=[{"id": 100, "seasonNumber": 1, "number": 1, "name": "Pilot", "aired": "2025-01-01"}]
        )
        with (
            patch(
                "core.episode_order.tmdb.get_show",
                AsyncMock(return_value={"external_ids": {"tvdb_id": 389597}, "seasons": [{"season_number": 1}]}),
            ),
            patch(
                "core.episode_order.tmdb.get_season",
                AsyncMock(return_value={"episodes": [
                    {"id": 1, "season_number": 1, "episode_number": 1, "name": "Pilot", "air_date": "2025-01-01"}
                ]}),
            ),
            patch("core.episode_order.tmdb.get_episode_external_ids", AsyncMock(return_value={"tvdb_id": None})),
            patch(
                "core.episode_order.tvdb.get_series",
                AsyncMock(return_value={"seasons": [{"number": 1, "type": {"type": "official"}}]}),
            ),
            patch("core.episode_order.tvdb.get_series_episodes", get_tvdb_episodes),
        ):
            await ensure_episode_order_mapping(db, 127532, "tmdb-key", "tvdb-key", force=True)

        self.assertEqual(get_tvdb_episodes.call_args.kwargs["language"], "eng")

    async def test_without_force_the_shared_tmdb_cache_is_used(self) -> None:
        # An already-mapped show short-circuits before any tvdb.* call, so
        # only tmdb.get_show's cache behavior is observable on this path.
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([SimpleNamespace(tvdb_id=10414110)])

        get_show = AsyncMock(return_value={"external_ids": {"tvdb_id": 389597}})
        with patch("core.episode_order.tmdb.get_show", get_show):
            await ensure_episode_order_mapping(db, 127532, "tmdb-key", "tvdb-key")

        self.assertIsNotNone(get_show.call_args.kwargs["cache_ttl"])




    def test_rejects_unknown_episode_order(self) -> None:
        # Legacy values normalise to the new key grammar (#174 compat shim).
        self.assertEqual(validate_episode_order("tmdb"), "tmdb:aired")
        self.assertEqual(validate_episode_order("tvdb"), "tvdb:official")
        self.assertEqual(validate_episode_order("tvdb:dvd"), "tvdb:dvd")
        self.assertEqual(validate_episode_order("tmdb:group:12345"), "tmdb:group:12345")
        with self.assertRaisesRegex(ValueError, "Unsupported episode order"):
            validate_episode_order("absolute")
        with self.assertRaisesRegex(ValueError, "Unsupported episode order"):
            validate_episode_order("tvdb:bogus")




class MatchTmdbToTvdbEpisodesTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_tvdb_episode_backs_at_most_one_mapping(self) -> None:
        # TMDB pointing two of its episodes at the same TVDB episode (seen
        # on The Daily Show, #412) must not produce two rows with the same
        # (series, tvdb_id) - the unique constraint would reject the whole
        # batch and nothing would ever be persisted for the show.
        tmdb_episodes = [
            {"id": 1, "season_number": 0, "episode_number": 31, "name": "Special", "air_date": "2012-09-24"},
            {"id": 2, "season_number": 18, "episode_number": 1, "name": "Monday", "air_date": "2012-09-24"},
            {"id": 3, "season_number": 18, "episode_number": 2, "name": "Tuesday", "air_date": "2012-09-25"},
        ]
        tvdb_episodes = [
            {"id": 4404874, "seasonNumber": 18, "number": 1, "name": "Special", "aired": "2012-09-24"},
            {"id": 4404875, "seasonNumber": 18, "number": 2, "name": "Tuesday", "aired": "2012-09-25"},
        ]

        async def external_ids(series_tmdb_id, season, episode, api_key=None):
            # Episodes 1 and 2 both carry TVDB id 4404874; episode 3 has none.
            return {"tvdb_id": 4404874 if (season, episode) in ((0, 31), (18, 1)) else None}

        with patch("core.episode_order.tmdb.get_episode_external_ids", external_ids):
            mappings = await _match_tmdb_to_tvdb_episodes(tmdb_episodes, tvdb_episodes, 2224, "tmdb-key")

        by_tmdb = {(m.tmdb_season_number, m.tmdb_episode_number): m for m in mappings}
        self.assertEqual(set(by_tmdb), {(0, 31), (18, 2)})
        self.assertEqual(by_tmdb[(0, 31)].tvdb_id, 4404874)
        self.assertEqual(by_tmdb[(0, 31)].match_method, "external_id")
        self.assertEqual(by_tmdb[(18, 2)].tvdb_id, 4404875)
        self.assertEqual(len({m.tvdb_id for m in mappings}), len(mappings))

    async def test_series_name_prefixed_special_is_matched_by_title_and_date(self) -> None:
        tmdb_episodes = [
            {"id": 1, "season_number": 0, "episode_number": 1, "name": "White Lovers", "air_date": "1989-03-01"},
            {"id": 2, "season_number": 0, "episode_number": 2, "name": "Hawaiian Suspense", "air_date": "1989-04-01"},
        ]
        tvdb_episodes = [
            {"id": 61, "seasonNumber": 0, "number": 6, "name": "Kimagure Orange Road: White Lovers", "aired": "1989-03-01"},
            {"id": 62, "seasonNumber": 0, "number": 7, "name": "Kimagure Orange Road: Hawaiian Suspense", "aired": "1989-04-01"},
        ]
        with patch("core.episode_order.tmdb.get_episode_external_ids", AsyncMock(return_value={"tvdb_id": None})):
            mappings = await _match_tmdb_to_tvdb_episodes(tmdb_episodes, tvdb_episodes, 9103, "tmdb-key")
        got = {(m.tmdb_season_number, m.tmdb_episode_number): (m.tvdb_id, m.match_method) for m in mappings}
        self.assertEqual(got, {(0, 1): (61, "title_date"), (0, 2): (62, "title_date")})

    async def test_used_tvdb_ids_seed_applies_to_external_id_matches_too(self) -> None:
        tmdb_episodes = [
            {"id": 1, "season_number": 1, "episode_number": 1, "name": "Pilot", "air_date": "2020-01-01"},
        ]
        tvdb_episodes = [
            {"id": 10, "seasonNumber": 1, "number": 1, "name": "Pilot", "aired": "2020-01-01"},
        ]
        with patch("core.episode_order.tmdb.get_episode_external_ids", AsyncMock(return_value={"tvdb_id": 10})):
            mappings = await _match_tmdb_to_tvdb_episodes(
                tmdb_episodes, tvdb_episodes, 1, "tmdb-key", used_tvdb_ids={10},
            )
        # Already mapped to another TMDB episode in an earlier (incremental)
        # pass - not available, by either matching method.
        self.assertEqual(mappings, [])


class TitlesMatchTests(unittest.TestCase):
    """#351: TVDB prefixes the series name onto specials ("Kimagure Orange
    Road: White Lovers" against TMDB's "White Lovers")."""

    def _match(self, tmdb_title, tvdb_title, distance):
        return _titles_match(_normalise_title(tmdb_title), _normalise_title(tvdb_title), distance)

    def test_equal_titles_within_a_day_match(self):
        self.assertTrue(self._match("Pilot", "Pilot", 0))
        self.assertTrue(self._match("Pilot", "Pilot", 1))

    def test_equal_titles_with_an_unknown_date_still_match(self):
        self.assertTrue(self._match("Pilot", "Pilot", None))

    def test_equal_titles_far_apart_in_time_do_not_match(self):
        self.assertFalse(self._match("Pilot", "Pilot", 30))

    def test_series_name_prefix_matches_when_dates_agree(self):
        self.assertTrue(self._match("White Lovers", "Kimagure Orange Road: White Lovers", 0))
        self.assertTrue(self._match("Kimagure Orange Road: White Lovers", "White Lovers", 1))

    def test_prefix_match_needs_a_known_date(self):
        self.assertFalse(self._match("White Lovers", "Kimagure Orange Road: White Lovers", None))

    def test_prefix_match_rejected_when_dates_disagree(self):
        self.assertFalse(self._match("White Lovers", "Kimagure Orange Road: White Lovers", 2))

    def test_very_short_title_is_not_matched_as_a_suffix(self):
        self.assertFalse(self._match("Go", "Let It Go", 0))

    def test_different_titles_do_not_match(self):
        self.assertFalse(self._match("Hawaiian Suspense", "Kimagure Orange Road: White Lovers", 0))

    def test_empty_titles_never_match(self):
        self.assertFalse(self._match("", "", 0))


class MergeEpisodeMediaTests(unittest.IsolatedAsyncioTestCase):
    """#162: _merge_episode_media moves every reference from a divergent
    (TVDB-numbered) episode Media row onto the canonical (TMDB-numbered) one,
    deduplicating instead of moving wherever that would violate a table's
    real uniqueness (one row per user/list/rewatch-cycle)."""

    def setUp(self):
        self.canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, title="Ep", season_number=1, episode_number=25, show_id=9)
        self.divergent = Media(id=2, tmdb_id=200, media_type=MediaType.episode, title="Ep", season_number=2, episode_number=1, show_id=9)

    def _db(self, side_effect):
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=side_effect)
        db.delete = AsyncMock()
        db.flush = AsyncMock()
        return db

    async def test_watch_events_are_bulk_reassigned_and_divergent_row_deleted(self) -> None:
        db = self._db([
            None,  # update(WatchEvent)
            _ExistingResult([]),  # RewatchProgress divergent
            _ExistingResult([]),  # PlaybackProgress divergent
            _ExistingResult([]),  # Rating divergent
            _ExistingResult([]),  # ListItem divergent
            _ExistingResult([]),  # Collection divergent
            None,  # update(Comment)
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        db.delete.assert_awaited_once_with(self.divergent)
        db.flush.assert_awaited()

    async def test_rewatch_progress_moves_or_dedupes_per_rewatch_cycle(self) -> None:
        moves = RewatchProgress(id=10, rewatch_id=1, media_id=self.divergent.id)
        clashes = RewatchProgress(id=11, rewatch_id=2, media_id=self.divergent.id)
        db = self._db([
            None,
            _ExistingResult([moves, clashes]),
            _ScalarOneResult(None),  # no canonical row for rewatch_id=1 - moves
            _ScalarOneResult(RewatchProgress(id=99, rewatch_id=2, media_id=self.canonical.id)),  # clash
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            None,
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        self.assertEqual(moves.media_id, self.canonical.id)
        db.delete.assert_any_call(clashes)

    async def test_playback_progress_moves_or_dedupes_per_user(self) -> None:
        moves = PlaybackProgress(id=10, user_id=1, media_id=self.divergent.id)
        clashes = PlaybackProgress(id=11, user_id=2, media_id=self.divergent.id)
        db = self._db([
            None,
            _ExistingResult([]),
            _ExistingResult([moves, clashes]),
            _ScalarOneResult(None),  # user 1 has no canonical progress - moves
            _ScalarOneResult(PlaybackProgress(id=99, user_id=2, media_id=self.canonical.id)),  # clash
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            None,
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        self.assertEqual(moves.media_id, self.canonical.id)
        db.delete.assert_any_call(clashes)

    async def test_rating_moves_or_dedupes_per_user(self) -> None:
        moves = Rating(id=10, user_id=1, media_id=self.divergent.id, rating=8.0)
        clashes = Rating(id=11, user_id=2, media_id=self.divergent.id, rating=6.0)
        db = self._db([
            None,
            _ExistingResult([]), _ExistingResult([]),
            _ExistingResult([moves, clashes]),
            _ScalarOneResult(None),  # user 1 has no canonical rating - moves
            _ScalarOneResult(Rating(id=99, user_id=2, media_id=self.canonical.id, rating=9.0)),  # clash
            _ExistingResult([]), _ExistingResult([]),
            None,
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        self.assertEqual(moves.media_id, self.canonical.id)
        db.delete.assert_any_call(clashes)

    async def test_list_item_moves_or_dedupes_per_list(self) -> None:
        moves = ListItem(id=10, list_id=1, media_id=self.divergent.id)
        clashes = ListItem(id=11, list_id=2, media_id=self.divergent.id)
        db = self._db([
            None,
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            _ExistingResult([moves, clashes]),
            _ScalarOneResult(None),  # list 1 has no canonical item - moves
            _ScalarOneResult(ListItem(id=99, list_id=2, media_id=self.canonical.id)),  # clash
            _ExistingResult([]),
            None,
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        self.assertEqual(moves.media_id, self.canonical.id)
        db.delete.assert_any_call(clashes)

    async def test_collection_moves_or_dedupes_per_user(self) -> None:
        moves = Collection(id=10, user_id=1, media_id=self.divergent.id)
        clashes = Collection(id=11, user_id=2, media_id=self.divergent.id)
        db = self._db([
            None,
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            _ExistingResult([moves, clashes]),
            _ScalarOneResult(None),  # user 1 has no canonical collection entry - moves
            _ScalarOneResult(Collection(id=99, user_id=2, media_id=self.canonical.id)),  # clash
            None,
        ])
        await _merge_episode_media(db, self.canonical, self.divergent)
        self.assertEqual(moves.media_id, self.canonical.id)
        db.delete.assert_any_call(clashes)


class ReconcileDivergentEpisodeMediaTests(unittest.IsolatedAsyncioTestCase):
    def _show(self):
        return SimpleNamespace(id=9, tmdb_id=100, tvdb_id=389597)

    async def test_no_op_when_positions_already_match(self) -> None:
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([
            SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=1, tvdb_season_number=1, tvdb_episode_number=1),
        ])
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats, {"merged": 0, "checked": 0})

    async def test_no_op_when_only_one_side_of_the_pair_exists(self) -> None:
        canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        db = AsyncMock()
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1)]),
            _ScalarOneResult(canonical),  # canonical found
            _ScalarOneResult(None),  # divergent not found - nothing to merge
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats["merged"], 0)

    async def test_merges_a_genuinely_divergent_pair(self) -> None:
        canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        # tmdb_id=700 matches the mapping's tvdb_id below - this is exactly
        # what enrich_episode_from_tvdb stores for the TVDB-fallback-created
        # artifact of this mapped episode (core/enrichment.py).
        divergent = Media(id=2, tmdb_id=700, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)
        db = AsyncMock()
        db.begin_nested = MagicMock(return_value=_NestedTxn())
        db.delete = AsyncMock()
        db.flush = AsyncMock()
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1, tvdb_id=700)]),
            _ScalarOneResult(canonical),
            _ScalarOneResult(divergent),
            None,  # update(WatchEvent)
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            None,  # update(Comment)
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats, {"merged": 1, "checked": 1})
        db.delete.assert_awaited_once_with(divergent)

    async def test_merges_a_divergent_row_identified_by_tvdb_id(self) -> None:
        # #447: since the dual-identity change the TVDB episode id lives in
        # Media.tvdb_id and tmdb_id is NULL for a TVDB-only episode.
        canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        divergent = Media(id=2, tmdb_id=None, tvdb_id=700, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)
        db = AsyncMock()
        db.begin_nested = MagicMock(return_value=_NestedTxn())
        db.delete = AsyncMock()
        db.flush = AsyncMock()
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1, tvdb_id=700)]),
            _ScalarOneResult(canonical),
            _ScalarOneResult(divergent),
            None,  # update(WatchEvent)
            _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]), _ExistingResult([]),
            None,  # update(Comment)
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats, {"merged": 1, "checked": 1})
        db.delete.assert_awaited_once_with(divergent)

    async def test_does_not_merge_when_tvdb_id_differs_even_if_tmdb_id_collides(self) -> None:
        # A row with its own, different tvdb_id is a different episode; a
        # tmdb_id that happens to equal the mapping's tvdb_id must not count.
        canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        other = Media(id=3, tmdb_id=700, tvdb_id=555, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)
        db = AsyncMock()
        db.begin_nested = MagicMock(return_value=_NestedTxn())
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1, tvdb_id=700)]),
            _ScalarOneResult(canonical),
            _ScalarOneResult(other),
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats["merged"], 0)
        db.begin_nested.assert_not_called()

    async def test_does_not_merge_an_unrelated_episode_at_the_same_raw_position(self) -> None:
        # Regression: TVDB and TMDB can assign different, unrelated episodes
        # to the same numeric (season, episode) slot. A Media row sitting at
        # the mapping's raw TVDB position is only safe to merge if it's
        # provably the TVDB-fallback artifact for THIS episode (tmdb_id ==
        # mapping.tvdb_id) - otherwise it's a real, different episode that
        # happens to share the same numbers, and merging it would corrupt
        # both episodes' watch history/ratings/etc.
        canonical = Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        unrelated_real_episode = Media(id=3, tmdb_id=999, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)
        db = AsyncMock()
        db.begin_nested = MagicMock(return_value=_NestedTxn())
        db.delete = AsyncMock()
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1, tvdb_id=700)]),
            _ScalarOneResult(canonical),
            _ScalarOneResult(unrelated_real_episode),
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats["merged"], 0)
        db.begin_nested.assert_not_called()
        db.delete.assert_not_awaited()

    async def test_scoped_to_one_tvdb_season_when_given(self) -> None:
        db = AsyncMock()
        db.execute.return_value = _ExistingResult([])
        await reconcile_divergent_episode_media(db, self._show(), season_number=3)
        stmt = db.execute.call_args.args[0]
        self.assertIn("tvdb_season_number", str(stmt))

    async def test_one_bad_pair_does_not_abort_the_rest(self) -> None:
        # begin_nested raising must be caught and logged, not propagated -
        # this always runs as a side effect of a webhook or mapping job.
        db = AsyncMock()
        db.begin_nested = MagicMock(side_effect=RuntimeError("boom"))
        db.execute.side_effect = [
            _ExistingResult([SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1, tvdb_id=700)]),
            _ScalarOneResult(Media(id=1, tmdb_id=100, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)),
            _ScalarOneResult(Media(id=2, tmdb_id=700, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)),
        ]
        stats = await reconcile_divergent_episode_media(db, self._show())
        self.assertEqual(stats, {"merged": 0, "checked": 1})




class BatchedLookupTests(unittest.IsolatedAsyncioTestCase):
    """Regression tests for #186: enrich_with_state needs batched forms of
    get_episode_order/the TMDB->TVDB mapping lookup to attach the user's
    episode-order preference and translated positions to every item on a
    page in a fixed number of queries, not one per show."""

    async def test_get_episode_orders_for_series_keys_by_series_tmdb_id(self) -> None:
        rows = [
            UserShowEpisodeOrder(user_id=7, series_tmdb_id=100, episode_order="tvdb", tvdb_id=900),
            UserShowEpisodeOrder(user_id=7, series_tmdb_id=200, episode_order="tmdb", tvdb_id=None),
        ]
        db = AsyncMock()
        db.execute.return_value = _ExistingResult(rows)

        result = await get_episode_orders_for_series(db, user_id=7, series_tmdb_ids=[100, 200, 300])

        self.assertEqual(set(result.keys()), {100, 200})
        self.assertEqual(result[100].episode_order, "tvdb")
        self.assertEqual(result[200].episode_order, "tmdb")

    async def test_get_episode_orders_for_series_empty_input_skips_query(self) -> None:
        db = AsyncMock()
        result = await get_episode_orders_for_series(db, user_id=7, series_tmdb_ids=[])
        self.assertEqual(result, {})
        db.execute.assert_not_called()




import os

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from sqlalchemy.dialects.postgresql import JSONB as _JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker as _async_sessionmaker, create_async_engine as _create_async_engine
from sqlalchemy.ext.compiler import compiles as _compiles
from sqlalchemy.pool import StaticPool as _StaticPool

from core import episode_order as _eo
from core import tmdb as _tmdb


@_compiles(_JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(type_, compiler, **kw):  # pragma: no cover - dialect shim
    return "JSON"


class OrderKeyHelpersTests(unittest.TestCase):
    def test_normalize_order_key(self) -> None:
        self.assertEqual(_eo.normalize_order_key(None), "tmdb:aired")
        self.assertEqual(_eo.normalize_order_key(""), "tmdb:aired")
        self.assertEqual(_eo.normalize_order_key("tmdb"), "tmdb:aired")
        self.assertEqual(_eo.normalize_order_key("tvdb"), "tvdb:official")
        self.assertEqual(_eo.normalize_order_key("tvdb:dvd"), "tvdb:dvd")
        self.assertEqual(_eo.normalize_order_key("tmdb:group:9"), "tmdb:group:9")

    def test_is_aired_order(self) -> None:
        self.assertTrue(_eo.is_aired_order(None))
        self.assertTrue(_eo.is_aired_order("tmdb"))
        self.assertFalse(_eo.is_aired_order("tvdb"))
        self.assertFalse(_eo.is_aired_order("tvdb:dvd"))

    def test_tvdb_season_type(self) -> None:
        self.assertEqual(_eo._tvdb_season_type("tvdb:dvd"), "dvd")
        self.assertEqual(_eo._tvdb_season_type("tvdb:official"), "official")
        self.assertEqual(_eo._tvdb_season_type("tvdb:type:4271"), "4271")


class OrderPositionsFromTmdbGroupTests(unittest.IsolatedAsyncioTestCase):
    async def test_maps_group_and_episode_order_to_display_numbers(self) -> None:
        payload = {
            "groups": [
                {"order": 1, "episodes": [
                    {"id": 20, "season_number": 1, "episode_number": 2, "order": 1},
                    {"id": 10, "season_number": 1, "episode_number": 1, "order": 0},
                ]},
                {"order": 0, "episodes": [
                    {"id": 30, "season_number": 2, "episode_number": 1, "order": 0},
                ]},
            ],
        }
        with patch.object(_tmdb, "get_episode_group", AsyncMock(return_value=payload)):
            rows = await _eo._order_positions_from_tmdb_group(
                99, "tmdb:group:abc", "k", None
            )

        by_eid = {r.tmdb_episode_id: r for r in rows}
        # groups sorted by .order -> the order:0 group is display season 1
        self.assertEqual((by_eid[30].display_season, by_eid[30].display_episode), (1, 1))
        self.assertEqual((by_eid[10].display_season, by_eid[10].display_episode), (2, 1))
        self.assertEqual((by_eid[20].display_season, by_eid[20].display_episode), (2, 2))
        self.assertEqual((by_eid[20].tmdb_season_number, by_eid[20].tmdb_episode_number), (1, 2))


class _PositionsDB(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import models  # noqa: F401
        from models.base import Base

        self.engine = _create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=_StaticPool,
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = _async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)


class BuildOrderPositionsTests(_PositionsDB):


    async def test_rebuild_is_skipped_without_force(self) -> None:
        payload = {"groups": [{"order": 0, "episodes": [
            {"id": 1, "season_number": 1, "episode_number": 1, "order": 0},
        ]}]}
        mock = AsyncMock(return_value=payload)
        with patch.object(_tmdb, "get_episode_group", mock):
            async with self.Session() as db:
                await _eo.build_order_positions(db, 7, "tmdb:group:a", tmdb_api_key="k")
                await db.commit()
            async with self.Session() as db:
                out = await _eo.build_order_positions(db, 7, "tmdb:group:a", tmdb_api_key="k")
        self.assertTrue(out.get("cached"))
        self.assertEqual(mock.await_count, 1)

    async def test_aired_order_is_a_noop(self) -> None:
        async with self.Session() as db:
            out = await _eo.build_order_positions(db, 1, "tmdb:aired")
        self.assertEqual(out["positions"], 0)

    async def test_tvdb_order_does_not_claim_a_tvdb_id_another_show_holds(self) -> None:
        # Regression: "Locked Up: The Oasis" (TMDB) and its TVDB-only twin
        # "Vis a Vis: El Oasis" are two Show rows for one series. Picking a
        # TVDB ordering on the TMDB row used to assign the twin's tvdb_id to
        # it and die on uq_shows_tvdb_id at autoflush. The id must be used
        # for the fetch without being persisted on the row.
        async with self.Session() as db:
            twin = ShowModel(tvdb_id=364495, tmdb_id=None, title="Vis a Vis: El Oasis", canonical_source="tvdb")
            tmdb_show = ShowModel(tmdb_id=45871, tvdb_id=None, title="Locked Up: The Oasis")
            db.add_all([twin, tmdb_show])
            await db.commit()
            tmdb_show_id = tmdb_show.id

        seen: dict = {}

        async def _fake_type_builder(db, series_tmdb_id, order_key, show_tvdb_id, *args, **kwargs):
            seen["tvdb_id"] = show_tvdb_id
            return [_eo.ShowEpisodePosition(
                series_tmdb_id=series_tmdb_id, order_key=order_key,
                display_season=1, display_episode=1, tmdb_episode_id=1,
                tmdb_season_number=1, tmdb_episode_number=1,
            )]

        with patch.object(_tmdb, "get_show", AsyncMock(return_value={"name": "Locked Up: The Oasis", "external_ids": {"tvdb_id": 364495}})), \
             patch.object(_eo, "_order_positions_from_tvdb_type", _fake_type_builder):
            async with self.Session() as db:
                show = await db.get(ShowModel, tmdb_show_id)
                out = await _eo.build_order_positions(
                    db, 45871, "tvdb:dvd", show=show, tmdb_api_key="k", tvdb_api_key="t",
                )
                await db.commit()

        self.assertEqual(out["positions"], 1)
        self.assertEqual(seen["tvdb_id"], 364495)
        async with self.Session() as db:
            self.assertIsNone((await db.get(ShowModel, tmdb_show_id)).tvdb_id)


class GetOrderKeysForSeriesTests(_PositionsDB):
    async def test_only_non_aired_shows_returned(self) -> None:
        async with self.Session() as db:
            db.add_all([
                UserShowEpisodeOrder(user_id=1, series_tmdb_id=100, episode_order="tvdb"),
                UserShowEpisodeOrder(user_id=1, series_tmdb_id=200, episode_order="tmdb:aired"),
                UserShowEpisodeOrder(user_id=1, series_tmdb_id=300, episode_order="tvdb:dvd"),
            ])
            await db.commit()
        async with self.Session() as db:
            keys = await _eo.get_order_keys_for_series(db, 1, [100, 200, 300, 400])
        self.assertEqual(keys, {100: "tvdb:official", 300: "tvdb:dvd"})




class LoadTvdbEpisodeIdPositionsTests(_PositionsDB):
    """#447: a Jellyfin/Emby item is resolved through its own TVDB episode id,
    so no assumption about the numbering the server reports is needed."""

    async def test_returns_canonical_position_only_where_orders_disagree(self) -> None:
        from models.episode_order import EpisodeOrderMapping

        def row(tmdb_s, tmdb_e, tvdb_s, tvdb_e, tvdb_id, series=100):
            return EpisodeOrderMapping(
                series_tmdb_id=series, tmdb_season_number=tmdb_s, tmdb_episode_number=tmdb_e,
                tmdb_episode_id=tvdb_id + 1, tvdb_id=tvdb_id,
                tvdb_season_number=tvdb_s, tvdb_episode_number=tvdb_e,
            )

        async with self.Session() as db:
            db.add_all([
                row(2, 79, 2, 21, 4562021),           # diverges
                row(1, 1, 1, 1, 4562001),             # same position both sides
                row(3, 5, 3, 6, 4562022, series=200),  # other series
            ])
            await db.commit()
            got = await _eo.load_tvdb_episode_id_positions(db, [100], [4562021, 4562001, 4562022, 999])

        self.assertEqual(got, {(100, 4562021): (2, 79)})

    async def test_empty_inputs_short_circuit(self) -> None:
        async with self.Session() as db:
            self.assertEqual(await _eo.load_tvdb_episode_id_positions(db, [], [1]), {})
            self.assertEqual(await _eo.load_tvdb_episode_id_positions(db, [1], []), {})


class _DefaultOrderResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class GetDefaultEpisodeOrderTests(unittest.IsolatedAsyncioTestCase):
    """Resolution order: the user's own setting, else the admin's server-wide
    one, else aired order - the same override chain as the TVDB API key. The
    result is a normalised order key, and it only applies to shows with no
    UserShowEpisodeOrder row of their own."""

    def _db(self, own, server):
        """First query reads user_settings, second global_settings."""
        return SimpleNamespace(execute=AsyncMock(side_effect=[
            _DefaultOrderResult(own), _DefaultOrderResult(server),
        ]))

    async def test_nothing_configured_anywhere_means_aired_order(self) -> None:
        self.assertEqual(await get_default_episode_order(self._db(None, None), 1), ORDER_AIRED)

    async def test_the_users_own_choice_wins(self) -> None:
        db = self._db("tmdb:aired", "tvdb:official")
        self.assertEqual(await get_default_episode_order(db, 1), ORDER_AIRED)
        # The server-wide value isn't even read once the user has their own.
        self.assertEqual(db.execute.await_count, 1)

    async def test_the_server_default_is_inherited_when_the_user_has_none(self) -> None:
        self.assertEqual(
            await get_default_episode_order(self._db(None, "tvdb:official"), 1), "tvdb:official"
        )

    async def test_a_legacy_value_is_normalised_on_the_way_out(self) -> None:
        # Rows written before #174 still say "tvdb"; every caller compares
        # order keys, so the resolver has to hand one back.
        self.assertEqual(await get_default_episode_order(self._db("tvdb", None), 1), "tvdb:official")


class _BulkJobDB:
    def __init__(self):
        self.executed = []
        self.commit = AsyncMock()
        self.rollback = AsyncMock()
        self.add = MagicMock()

    async def execute(self, stmt, *args, **kwargs):
        self.executed.append(stmt)
        return _EmptyResult()

    def job_values(self):
        """The bound values of every SyncJob UPDATE this run issued."""
        return [stmt.compile().params for stmt in self.executed]






class ApplyOrderToShowAiredTests(unittest.IsolatedAsyncioTestCase):
    """#379 review: aired order is stored as a row, not as the absence of one,
    so "put back on aired order" stays distinguishable from "never chose"."""

    def _db(self, preference):
        return SimpleNamespace(
            execute=AsyncMock(return_value=_ScalarOneResult(None)),
            delete=AsyncMock(),
            add=MagicMock(),
        ), preference

    async def test_an_existing_row_is_updated_not_deleted(self) -> None:
        preference = UserShowEpisodeOrder(
            user_id=7, series_tmdb_id=100, episode_order="tvdb:official", tvdb_id=900,
        )
        db, _ = self._db(preference)
        with patch("routers.shows.get_episode_order", AsyncMock(return_value=preference)):
            summary, tvdb_id = await _apply_order_to_show(db, 7, 100, "tmdb")

        self.assertEqual((summary, tvdb_id), (None, None))
        self.assertEqual(preference.episode_order, ORDER_AIRED)
        db.delete.assert_not_awaited()
        db.add.assert_not_called()

    async def test_a_show_without_a_row_gets_one(self) -> None:
        db, _ = self._db(None)
        with patch("routers.shows.get_episode_order", AsyncMock(return_value=None)):
            await _apply_order_to_show(db, 7, 100, ORDER_AIRED)

        db.add.assert_called_once()
        added = db.add.call_args.args[0]
        self.assertEqual(added.episode_order, ORDER_AIRED)
        self.assertEqual(added.series_tmdb_id, 100)
        db.delete.assert_not_awaited()




if __name__ == "__main__":
    unittest.main()


class BroadcastDateDriftTests(unittest.IsolatedAsyncioTestCase):
    async def test_distinctive_title_matches_across_broadcast_drift_and_probe(self):
        # More than ten episodes also exercises the preflight sample.
        titles = [f'Distinctive topic {i}' for i in range(15)] + ['Just the Job']
        canonical = [dict(id=i, season_number=5, episode_number=i, name=t, air_date='2013-08-13') for i, t in enumerate(titles, 1)]
        alternate = [dict(id=i+100, seasonNumber=10, number=i, name=t, aired='2013-08-31') for i, t in enumerate(titles, 1)]
        with patch('core.episode_order.tmdb.get_episode_external_ids', AsyncMock(return_value={})):
            mappings = await _match_tmdb_to_tvdb_episodes(canonical, alternate, 312415, 'key')
        self.assertEqual(len(mappings), 16)
        self.assertEqual({m.tvdb_season_number for m in mappings}, {10})

    async def test_duplicate_titles_are_ambiguous_across_date_drift(self):
        canonical = [dict(id=1, season_number=1, episode_number=1, name='Just the Job', air_date='2013-08-13')]
        alternate = [dict(id=i, seasonNumber=10, number=i, name='Just the Job', aired='2013-08-31') for i in (1, 2)]
        with patch('core.episode_order.tmdb.get_episode_external_ids', AsyncMock(return_value={})):
            mappings = await _match_tmdb_to_tvdb_episodes(canonical, alternate, 312415, 'key')
        self.assertEqual(mappings, [])

    def test_generic_titles_keep_strict_date_guard(self):
        for title in ('Episode 16', 'Part IV', 'Pilot', 'Special'):
            with self.subTest(title=title):
                self.assertFalse(_titles_match(_normalise_title(title), _normalise_title(title), 18))
