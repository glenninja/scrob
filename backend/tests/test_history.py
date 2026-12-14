import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")


from models.base import MediaType
from models.media import Media
from routers import history
from schemas import WatchEventCreate


class _Scalars:
    def __init__(self, item=None):
        self.item = item

    def first(self):
        if isinstance(self.item, list):
            return self.item[0] if self.item else None
        return self.item

    def all(self):
        if isinstance(self.item, list):
            return self.item
        return [] if self.item is None else [self.item]


class _Result:
    def __init__(self, item=None):
        self.item = item

    def scalars(self):
        return _Scalars(self.item)

    def scalar_one_or_none(self):
        return self.item

    def first(self):
        if isinstance(self.item, list):
            return self.item[0] if self.item else None
        return self.item

    def all(self):
        if isinstance(self.item, list):
            return self.item
        return [] if self.item is None else [self.item]


class _NestedTxn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False  # let exceptions propagate, like a real SAVEPOINT rollback


class _FakeSession:
    def __init__(self, results):
        self.added = []
        self.info = {}
        self.execute = AsyncMock(side_effect=[_Result(item) for item in results])
        self.flush = AsyncMock()
        self.commit = AsyncMock()

    def add(self, value):
        if isinstance(value, Media) and value.id is None:
            value.id = 101
        self.added.append(value)

    def begin_nested(self):
        return _NestedTxn()








_SEASON_PAYLOAD = {
    "episodes": [
        {"episode_number": 1, "id": 999, "name": "Ep 1", "air_date": "2020-01-01", "vote_average": 8.0, "still_path": None},
    ]
}
































class EffectiveRuntimeTests(unittest.TestCase):
    """#383: a NULL Media.runtime freezes the Now Playing bar - fall back to
    the cached tmdb_data.runtime for rows enriched before #169."""

    def _media(self, runtime, tmdb_runtime):
        return SimpleNamespace(runtime=runtime, tmdb_data={"runtime": tmdb_runtime} if tmdb_runtime is not None else {})

    def test_column_value_wins(self):
        self.assertEqual(history._effective_runtime(self._media(45, 50)), 45)

    def test_falls_back_to_tmdb_data(self):
        self.assertEqual(history._effective_runtime(self._media(None, 53)), 53)

    def test_tmdb_data_runtime_as_string_is_coerced(self):
        self.assertEqual(history._effective_runtime(self._media(None, "22")), 22)

    def test_zero_or_missing_or_junk_is_none(self):
        self.assertIsNone(history._effective_runtime(self._media(None, 0)))
        self.assertIsNone(history._effective_runtime(self._media(None, None)))
        self.assertIsNone(history._effective_runtime(self._media(None, "n/a")))
        self.assertIsNone(history._effective_runtime(SimpleNamespace(runtime=None, tmdb_data=None)))


class WatchEventSourceTests(unittest.TestCase):
    def _make(self, **extra):
        return WatchEventCreate(tmdb_id=1, media_type=MediaType.movie, **extra)

    def test_source_defaults_to_manual(self):
        self.assertEqual(self._make().source, "manual")

    def test_custom_source_accepted(self):
        self.assertEqual(self._make(source="silo").source, "silo")

    def test_builtin_source_name_accepted(self):
        self.assertEqual(self._make(source="plex").source, "plex")

    def test_malformed_source_rejected(self):
        for bad in ("Silo", "", "has space", "x" * 17):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._make(source=bad)


if __name__ == "__main__":
    unittest.main()
