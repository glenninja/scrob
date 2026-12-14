import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")







class _AllResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _ScalarsResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _ScalarOneResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _QueuedSession:
    """Returns canned results from execute() in call order - matches how
    credits_stats/maybe_backfill_credits issue a small, fixed sequence of
    queries, same fake-session style used elsewhere in tests/test_sync.py."""

    def __init__(self, results):
        self._results = list(results)

    async def execute(self, stmt):
        return self._results.pop(0)


class _Credit:
    def __init__(self, media_type, tmdb_id, cast=None, directors=None, writers=None, studios=None, networks=None):
        self.media_type = media_type
        self.tmdb_id = tmdb_id
        self.cast = cast or []
        self.directors = directors or []
        self.writers = writers or []
        self.studios = studios or []
        self.networks = networks or []






if __name__ == "__main__":
    unittest.main()
