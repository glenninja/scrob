import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

import schemas
from dependencies import get_current_user
from routers import auth


def _test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth.router, prefix="/auth")
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1)
    return app


class IntegrationCredentialContractTests(unittest.TestCase):

    def test_secret_fields_are_redacted_from_model_representations(self) -> None:
        secret = "credential-that-must-not-be-logged"
        api_key_request = schemas.ApiKeyTestRequest(key=secret)
        connection_request = schemas.ServiceConnectionTestRequest(
            url="https://media.example",
            token=secret,
        )

        self.assertNotIn(secret, repr(api_key_request))
        self.assertNotIn(secret, repr(connection_request))




class _SettingsFakeDB:
    """Queues results for db.execute() in call order: the UserSettings lookup,
    then _settings_response's GlobalSettings lookup."""

    def __init__(self, settings):
        self._results = [settings, None]
        self.commit = AsyncMock()
        self.refresh = AsyncMock()

    async def execute(self, stmt):
        item = self._results.pop(0) if self._results else None
        return SimpleNamespace(scalar_one_or_none=lambda: item)

    def add(self, obj):
        pass






class _GlobalSettingsFakeDB:
    """Queues a single result for _settings_response's own GlobalSettings
    lookup (unlike _SettingsFakeDB, which also fronts a UserSettings lookup
    update_user_settings does first - _settings_response takes settings
    directly and only queries once)."""

    def __init__(self, global_settings):
        self._global_settings = global_settings

    async def execute(self, stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self._global_settings)




class _RegisterFakeDB:
    """Queues results for register()'s db.execute() calls in order: the
    registration-allowed count check, the existing-user lookup, and the
    is_first_user count check."""

    def __init__(self, count: int, existing_user=None):
        self._results = [count, existing_user, count]
        self.commit = AsyncMock()
        self.refresh = AsyncMock()
        self.added: list = []

    async def execute(self, stmt):
        item = self._results.pop(0)
        if isinstance(item, int):
            return SimpleNamespace(scalar_one=lambda item=item: item)
        return SimpleNamespace(scalar_one_or_none=lambda item=item: item)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


class RegisterRoleEscalationTests(unittest.IsolatedAsyncioTestCase):
    """Regression (#226): role was taken directly from the registration
    request body, and role == "admin" grants elevated access in several
    routers independently of is_admin (comments.py, lists.py, profile.py) -
    a self-registering user could escalate by posting {"role": "admin"}.
    Calls register.__wrapped__ to bypass the @limiter.limit decorator, which
    needs a real starlette Request; functools.wraps keeps the undecorated
    function reachable there."""

    async def test_role_admin_in_request_body_is_ignored_for_non_first_user(self) -> None:
        from models.base import UserRole

        db = _RegisterFakeDB(count=3)
        user_in = schemas.UserCreate(
            email="attacker@example.com",
            username="attacker",
            password="password123",
            role=UserRole.admin,
        )
        with patch.object(auth.app_settings, "enable_registrations", True), \
             patch.object(auth.app_settings, "registration_max_allowed_users", 0), \
             patch.object(auth.app_settings, "require_email_validation", False):
            new_user = await auth.register.__wrapped__(SimpleNamespace(), user_in, db)

        self.assertEqual(new_user.role, UserRole.user)
        self.assertFalse(new_user.is_admin)

    async def test_first_user_still_becomes_admin_regardless_of_requested_role(self) -> None:
        from models.base import UserRole

        db = _RegisterFakeDB(count=0)
        user_in = schemas.UserCreate(
            email="first@example.com",
            username="first",
            password="password123",
            role=UserRole.user,
        )
        with patch.object(auth.app_settings, "require_email_validation", False):
            new_user = await auth.register.__wrapped__(SimpleNamespace(), user_in, db)

        self.assertEqual(new_user.role, UserRole.admin)
        self.assertTrue(new_user.is_admin)


if __name__ == "__main__":
    unittest.main()
