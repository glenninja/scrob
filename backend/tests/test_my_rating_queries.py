import os
import unittest

from sqlalchemy.dialects import postgresql

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")



class _Result:
    def __init__(self, *, count=None, items=None):
        self.count = count
        self.items = items or []

    def scalar_one(self):
        return self.count

    def scalars(self):
        return self

    def all(self):
        return self.items


def _sql(statement) -> str:
    return str(statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    ))




if __name__ == "__main__":
    unittest.main()
