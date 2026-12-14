import secrets
import pyotp
import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import delete, func, or_, and_
from datetime import datetime, timedelta, timezone
from typing import Optional
import jwt
from jwt import PyJWTError

from db import get_db
from models.base import UserRole
from models.users import User, TotpBackupCode
from models.email_activation import EmailActivation
from models.oauth_device import OAuthDeviceGrant
from core.security import (
    verify_password,
    get_password_hash,
    create_access_token,
    session_lifetime,
    hash_opaque_token,
    generate_opaque_token,
    ALGORITHM,
)
from core.config import settings as app_settings
from core.email import send_activation_email
from core.limiter import limiter
import schemas
from dependencies import get_current_user, oauth2_scheme
from core.timeutil import utcnow

logger = logging.getLogger(__name__)


def _generate_api_key() -> str:
    return secrets.token_urlsafe(32)

router = APIRouter()


async def _registration_allowed(db: AsyncSession) -> bool:
    """Returns True if registration is currently open."""
    count_result = await db.execute(select(func.count()).select_from(User))
    count = count_result.scalar_one()

    # Always allow the very first user regardless of settings
    if count == 0:
        return True

    if not app_settings.enable_registrations:
        return False

    # 0 means unlimited; otherwise enforce the cap
    if app_settings.registration_max_allowed_users > 0:
        return count < app_settings.registration_max_allowed_users

    return True


async def _find_user_for_login(db: AsyncSession, typed: str) -> User | None:
    """Resolve the username typed on the login form (#427). Surrounding spaces
    (mobile keyboard autocomplete) are ignored and case doesn't matter, unless
    two accounts differ only by case - an exact match always wins, and an
    ambiguous case-insensitive match finds nobody rather than guessing."""
    typed = typed.strip()
    exact = (await db.execute(select(User).where(User.username == typed))).scalar_one_or_none()
    if exact:
        return exact
    loose = (await db.execute(select(User).where(func.lower(User.username) == typed.lower()).limit(2))).scalars().all()
    return loose[0] if len(loose) == 1 else None


@router.post("/register", response_model=schemas.User)
@limiter.limit("10/minute")
async def register(request: Request, user_in: schemas.UserCreate, db: AsyncSession = Depends(get_db)):
    if not await _registration_allowed(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registrations are disabled.",
        )

    query = select(User).where(
        (User.email == user_in.email) | (func.lower(User.username) == user_in.username.strip().lower())
    )
    result = await db.execute(query)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User with this email or username already exists",
        )

    count_result = await db.execute(select(func.count()).select_from(User))
    is_first_user = count_result.scalar_one() == 0

    email_confirmed = not app_settings.require_email_validation
    new_user = User(
        email=user_in.email,
        username=user_in.username.strip(),
        password_hash=get_password_hash(user_in.password),
        api_key=_generate_api_key(),
        # Never take the role from the request body: role == "admin" grants
        # elevated access in several routers independently of is_admin, so a
        # self-registering user could escalate by posting {"role": "admin"}.
        # The first user is the bootstrap admin, so it gets both is_admin and
        # the admin role (some routers check role, others is_admin).
        role=UserRole.admin if is_first_user else UserRole.user,
        is_admin=is_first_user,
        email_confirmed=email_confirmed,
    )
    db.add(new_user)
    await db.flush()  # get new_user.id before commit

    if app_settings.require_email_validation:
        token = secrets.token_urlsafe(32)
        activation = EmailActivation(user_id=new_user.id, email=new_user.email, token=token)
        db.add(activation)
        await db.commit()
        await db.refresh(new_user, attribute_names=["profile"])
        try:
            await send_activation_email(new_user.email, token)
        except Exception as exc:
            logger.error("Failed to send activation email to %s: %s", new_user.email, exc)
    else:
        await db.commit()
        await db.refresh(new_user, attribute_names=["profile"])

    return new_user

def _session_claims(remember: bool) -> Optional[dict]:
    """Extra claims on a user login token. `rem` records "Stay logged in" so
    a renewed token keeps the same lifetime as the one it replaces."""
    return {"rem": True} if remember else None


@router.post("/login", response_model=schemas.Token)
@limiter.limit("10/minute")
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    remember: bool = Form(False),
    db: AsyncSession = Depends(get_db),
):
    if app_settings.oidc_enabled and app_settings.oidc_disable_password_login:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password login is disabled. Please use SSO.",
        )

    user = await _find_user_for_login(db, form_data.username)

    if not user or not user.password_hash or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if app_settings.require_email_validation and not user.email_confirmed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email not confirmed. Please check your inbox and click the activation link.",
        )

    if user.totp_enabled:
        temp_token = create_access_token(
            subject=user.id,
            expires_delta=timedelta(minutes=10),
            extra_claims={"type": "2fa_pending", "remember": remember},
        )
        return {"requires_2fa": True, "temp_token": temp_token}

    lifetime = session_lifetime(remember)
    access_token = create_access_token(
        subject=user.id, expires_delta=lifetime, extra_claims=_session_claims(remember)
    )
    return {"access_token": access_token, "token_type": "bearer", "expires_in": int(lifetime.total_seconds())}


@router.get("/has-users")
async def has_users(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(func.count()).select_from(User))
    return {"has_users": result.scalar_one() > 0}


# Re-issue a login token with a fresh expiry (sliding session). The frontend
# calls this on page loads so an active user is never logged out, while an idle
# one still expires after the normal 7 days (or SESSION_REMEMBER_DAYS).
SESSION_RENEW_MIN_AGE_SECONDS = 5 * 60


@router.post("/session/renew")
async def renew_session(
    token: str = Depends(oauth2_scheme),
    current_user: User = Depends(get_current_user),
):
    try:
        payload = jwt.decode(token, app_settings.secret_key, algorithms=[ALGORITHM])
    except PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    # Only plain login tokens slide; typed ones (device grants, 2FA) never do.
    if payload.get("type"):
        return {"access_token": None, "expires_in": None}

    remember = bool(payload.get("rem"))
    lifetime = session_lifetime(remember)
    remaining = float(payload.get("exp", 0)) - datetime.now(timezone.utc).timestamp()
    if remaining > lifetime.total_seconds() - SESSION_RENEW_MIN_AGE_SECONDS:
        # Issued moments ago, nothing to gain from minting another.
        return {"access_token": None, "expires_in": int(remaining)}

    new_token = create_access_token(
        subject=current_user.id, expires_delta=lifetime, extra_claims=_session_claims(remember)
    )
    return {"access_token": new_token, "expires_in": int(lifetime.total_seconds())}


@router.get("/me", response_model=schemas.User)
async def read_users_me(current_user: User = Depends(get_current_user)):
    return current_user


# ── Media Server Connection CRUD ───────────────────────────────────────────────


# ── Scrobble-only connections ──────────────────────────────────────────────────


# ── "Login with Plex" (PIN auth) ──────────────────────────────────────────────

# user_id -> {"pin_id": int, "client_id": str, "created_at": datetime}. Transient;
# a pending PIN only needs to survive the ~2 min the user spends on app.plex.tv.
_PLEX_PIN_CACHE: dict[int, dict] = {}
_PLEX_PIN_TTL = timedelta(minutes=15)


# --- 2FA endpoints ---


@router.post("/2fa/verify-login", response_model=schemas.Token)
@limiter.limit("10/minute")
async def verify_2fa_login(
    request: Request,
    req: schemas.TotpVerifyLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
    )
    try:
        payload = jwt.decode(req.temp_token, app_settings.secret_key, algorithms=[ALGORITHM])
        if payload.get("type") != "2fa_pending":
            raise credentials_exception
        user_id = int(payload["sub"])
        remember = bool(payload.get("remember"))
    except (PyJWTError, ValueError, KeyError):
        raise credentials_exception
    lifetime = session_lifetime(remember)

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user or not user.totp_enabled:
        raise credentials_exception

    # Try TOTP code
    if pyotp.TOTP(user.totp_secret).verify(req.code, valid_window=1):
        return {
            "access_token": create_access_token(
                subject=user.id, expires_delta=lifetime, extra_claims=_session_claims(remember)
            ),
            "token_type": "bearer",
            "expires_in": int(lifetime.total_seconds()),
        }

    # Try backup code
    bc_result = await db.execute(
        select(TotpBackupCode).where(
            TotpBackupCode.user_id == user.id,
            TotpBackupCode.code == req.code,
            TotpBackupCode.used.is_(False),
        )
    )
    bc = bc_result.scalar_one_or_none()
    if bc:
        bc.used = True
        await db.commit()
        return {
            "access_token": create_access_token(
                subject=user.id, expires_delta=lifetime, extra_claims=_session_claims(remember)
            ),
            "token_type": "bearer",
            "expires_in": int(lifetime.total_seconds()),
        }

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid verification code")


# --- OAuth 2.0 Device Authorization Grant (RFC 8628), #331 -------------------
#
# Lets third-party clients (e.g. the Umbrella Kodi add-on) obtain a
# write-scoped access token without ever handling the user's password: the
# client shows a short code, the user approves it from any logged-in browser
# (so 2FA works untouched), and each grant is independently revocable from
# Connected Apps. The resulting token is scope-limited - dependencies.py
# rejects it on every account/security endpoint (see DEVICE_TOKEN_TYPE).
#
# All timestamps here are naive UTC (utcnow), matching the
# oauth_device_grants columns, so comparisons never mix aware/naive.

DEVICE_CODE_TTL = timedelta(minutes=15)
DEVICE_ACCESS_TOKEN_TTL = timedelta(hours=24)
DEVICE_POLL_INTERVAL = 5
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
SUPPORTED_DEVICE_SCOPES = {"write"}
# Crockford-ish alphabet: no 0/O/1/I/L to keep the code unambiguous on a TV.
_USER_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _generate_user_code() -> str:
    raw = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


@limiter.limit("10/minute")
async def device_code(
    request: Request,
    body: schemas.DeviceCodeRequest,
    db: AsyncSession = Depends(get_db),
):
    scope = (body.scope or "write").strip().lower()
    if scope not in SUPPORTED_DEVICE_SCOPES:
        raise HTTPException(status_code=400, detail="Unsupported scope")
    client_name = (body.client_name or "").strip()[:120] or "Unknown app"

    now = utcnow()
    # Opportunistic housekeeping so the table doesn't accumulate dead rows.
    await db.execute(
        delete(OAuthDeviceGrant).where(
            or_(
                and_(OAuthDeviceGrant.status.in_(("pending", "expired")), OAuthDeviceGrant.expires_at < now),
                and_(OAuthDeviceGrant.status == "denied", OAuthDeviceGrant.created_at < now - timedelta(days=7)),
                and_(OAuthDeviceGrant.revoked_at.isnot(None), OAuthDeviceGrant.revoked_at < now - timedelta(days=30)),
            )
        )
    )

    user_code = ""
    for _ in range(6):
        candidate = _generate_user_code()
        clash = await db.execute(select(OAuthDeviceGrant.id).where(OAuthDeviceGrant.user_code == candidate))
        if clash.scalar_one_or_none() is None:
            user_code = candidate
            break
    if not user_code:
        raise HTTPException(status_code=503, detail="Could not allocate a code, please retry")

    device_code_raw = generate_opaque_token()
    db.add(
        OAuthDeviceGrant(
            device_code_hash=hash_opaque_token(device_code_raw),
            user_code=user_code,
            client_name=client_name,
            scope=scope,
            status="pending",
            interval=DEVICE_POLL_INTERVAL,
            expires_at=now + DEVICE_CODE_TTL,
        )
    )
    await db.commit()

    base = app_settings.server_url.rstrip("/")
    verification_uri = f"{base}/link"
    return schemas.DeviceCodeResponse(
        device_code=device_code_raw,
        user_code=user_code,
        verification_uri=verification_uri,
        verification_uri_complete=f"{verification_uri}?code={user_code}",
        expires_in=int(DEVICE_CODE_TTL.total_seconds()),
        interval=DEVICE_POLL_INTERVAL,
    )


