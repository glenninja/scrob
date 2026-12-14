import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from models.sync import SyncStatus




class SyncStatusTests(unittest.TestCase):
    def test_running_exists_and_in_progress_does_not(self) -> None:
        # run_bingebase_push used SyncStatus.in_progress, which never existed,
        # so every Bingebase push died with AttributeError.
        self.assertTrue(hasattr(SyncStatus, "running"))
        self.assertFalse(hasattr(SyncStatus, "in_progress"))
