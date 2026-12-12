"""Scrob Mobile – the services the app uses: TMDB, Jellyfin, Radarr and Sonarr.

Settings → Services in the app. Everything is stored per user, where the rest of the
backend already looks first (UserSettings for TMDB/Radarr/Sonarr, one
MediaServerConnection of type "jellyfin"). Keys and tokens are never sent back to the
browser: GET only says whether one is saved, and a field left empty when saving
keeps the saved value.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core import jellyfin, radarr, sonarr, tmdb
from core.mobile_i18n import pick, user_language
from core.url_validator import validate_service_url
from db import get_db
from dependencies import get_current_user
from models.connections import MediaServerConnection
from models.sync import SyncJob
from models.users import User, UserSettings

router = APIRouter()

Arr = Literal["radarr", "sonarr"]
# Pull from Jellyfin every six hours as a safety net; the webhook gives what is watched at once.
AUTO_SYNC_HOURS = 6.0


async def _user_settings(db: AsyncSession, user_id: int) -> UserSettings:
    settings = (await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))).scalar_one_or_none()
    if settings is None:
        settings = UserSettings(user_id=user_id)
        db.add(settings)
        await db.flush()
    return settings


async def _jellyfin(db: AsyncSession, user_id: int) -> MediaServerConnection | None:
    return (await db.execute(
        select(MediaServerConnection)
        .where(MediaServerConnection.user_id == user_id, MediaServerConnection.type == "jellyfin")
        .order_by(MediaServerConnection.id)
    )).scalars().first()


def webhook_path(conn: MediaServerConnection, api_key: str) -> str:
    """The address to paste into Jellyfin's Webhook plugin, without the host."""
    return f"/api/proxy/webhooks/jellyfin/{conn.id}?api_key={api_key}"


async def _last_sync(db: AsyncSession, conn: MediaServerConnection) -> dict | None:
    """The latest pull from Jellyfin, so the app can show whether fetching works."""
    job = (await db.execute(
        select(SyncJob)
        .where(SyncJob.connection_id == conn.id, SyncJob.job_type == "pull")
        .order_by(SyncJob.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()
    if job is None:
        return None
    return {
        "status": job.status.value,
        "at": job.updated_at.isoformat() + "Z",
        "error": job.error_message,
    }


def _arr_out(s: UserSettings, kind: Arr) -> dict:
    out = {
        "configured": bool(getattr(s, f"{kind}_url") and getattr(s, f"{kind}_token")),
        "url": getattr(s, f"{kind}_url"),
        "quality_profile": getattr(s, f"{kind}_quality_profile"),
        "root_folder": getattr(s, f"{kind}_root_folder"),
        "tags": getattr(s, f"{kind}_tags") or [],
    }
    if kind == "sonarr":
        out["season_folder"] = s.sonarr_season_folder
    return out


@router.get("/services")
async def services(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    s = await _user_settings(db, user.id)
    conn = await _jellyfin(db, user.id)
    await db.commit()
    return {
        "tmdb": {"configured": bool(s.tmdb_api_key)},
        "jellyfin": {
            "configured": conn is not None,
            "url": conn.url if conn else None,
            "user_id": conn.server_user_id if conn else None,
            "user_name": conn.server_username if conn else None,
            "connection_id": conn.id if conn else None,
            "webhook_path": webhook_path(conn, user.api_key) if conn else None,
            "auto_sync_hours": conn.auto_sync_interval if conn else None,
            "last_sync": await _last_sync(db, conn) if conn else None,
        },
        "radarr": _arr_out(s, "radarr"),
        "sonarr": _arr_out(s, "sonarr"),
    }


# ── TMDB ─────────────────────────────────────────────────────────────────────

class TmdbIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=255)


@router.post("/services/tmdb")
async def save_tmdb(body: TmdbIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    key = body.key.strip()
    if not await tmdb.validate_api_key(key):
        lang = await user_language(db, user.id)
        raise HTTPException(status_code=400, detail=pick(lang, "TMDB godkände inte nyckeln", "TMDB didn't accept the key"))
    s = await _user_settings(db, user.id)
    s.tmdb_api_key = key
    await db.commit()
    return {"configured": True}


# ── Jellyfin ─────────────────────────────────────────────────────────────────

class JellyfinIn(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)
    # Empty: keep the saved key (when changing user or address).
    token: str | None = Field(None, max_length=255)
    user_id: str | None = Field(None, max_length=100)


async def _jellyfin_target(body: JellyfinIn, db: AsyncSession, user: User) -> tuple[str, str, MediaServerConnection | None, str]:
    lang = await user_language(db, user.id)
    url = (await validate_service_url(body.url.strip(), "Jellyfin URL")).rstrip("/")
    conn = await _jellyfin(db, user.id)
    token = (body.token or "").strip() or (conn.token if conn else "")
    if not token:
        raise HTTPException(status_code=400, detail=pick(lang, "API-nyckel saknas", "API key missing"))
    return url, token, conn, lang


@router.post("/services/jellyfin/users")
async def jellyfin_users(body: JellyfinIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Checks the address and key and lists Jellyfin's users to choose from."""
    url, token, _, lang = await _jellyfin_target(body, db, user)
    try:
        users = await jellyfin._get(url, token, "Users")
    except Exception:
        raise HTTPException(status_code=400, detail=pick(
            lang, "Fick inte kontakt med Jellyfin. Kontrollera adressen och API-nyckeln.",
            "Couldn't reach Jellyfin. Check the address and the API key."))
    items = users if isinstance(users, list) else []
    return {"users": [{"id": u.get("Id"), "name": u.get("Name")} for u in items if u.get("Id")]}


@router.post("/services/jellyfin")
async def save_jellyfin(body: JellyfinIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    url, token, conn, lang = await _jellyfin_target(body, db, user)
    if not body.user_id or not await jellyfin.validate_connection(url, token, body.user_id):
        raise HTTPException(status_code=400, detail=pick(
            lang, "Fick inte kontakt med Jellyfin med den användaren.", "Couldn't reach Jellyfin with that user."))
    try:
        name = (await jellyfin._get(url, token, f"Users/{body.user_id}")).get("Name")
    except Exception:
        name = None
    created = conn is None
    if conn is None:
        conn = MediaServerConnection(
            user_id=user.id, type="jellyfin", name="Jellyfin",
            sync_collection=True, sync_watched=True, sync_ratings=True, sync_playback=True,
            push_watched=False, push_collection=False, push_playback=False, push_ratings=False,
            auto_sync_interval=AUTO_SYNC_HOURS,
        )
        db.add(conn)
    # A connection made in the old interface may lack the scheduled pull; the app
    # relies on it whenever the webhook isn't set up, so turn it on.
    if conn.auto_sync_interval is None:
        conn.auto_sync_interval = AUTO_SYNC_HOURS
    conn.sync_watched = True
    conn.url = url
    conn.token = token
    conn.server_user_id = body.user_id
    conn.server_username = name
    await db.commit()
    await db.refresh(conn)
    return {"configured": True, "created": created, "connection_id": conn.id, "user_name": name,
            "webhook_path": webhook_path(conn, user.api_key)}


@router.delete("/services/jellyfin")
async def delete_jellyfin(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    conn = await _jellyfin(db, user.id)
    if conn is not None:
        await db.delete(conn)
        await db.commit()
    return {"configured": False}


# ── Radarr and Sonarr ────────────────────────────────────────────────────────

class ArrIn(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)
    # Empty: keep the saved key.
    token: str | None = Field(None, max_length=255)
    quality_profile: int | None = None
    root_folder: str | None = Field(None, max_length=500)
    tags: list[int] | None = None
    season_folder: bool | None = None


def _module(kind: Arr):
    return radarr if kind == "radarr" else sonarr


async def _arr_target(kind: Arr, body: ArrIn, db: AsyncSession, user: User) -> tuple[str, str, UserSettings, str]:
    lang = await user_language(db, user.id)
    name = "Radarr" if kind == "radarr" else "Sonarr"
    url = (await validate_service_url(body.url.strip(), f"{name} URL")).rstrip("/")
    s = await _user_settings(db, user.id)
    token = (body.token or "").strip() or (getattr(s, f"{kind}_token") or "")
    if not token:
        raise HTTPException(status_code=400, detail=pick(lang, "API-nyckel saknas", "API key missing"))
    if not await _module(kind).validate_connection(url, token):
        raise HTTPException(status_code=400, detail=pick(
            lang, f"Fick inte kontakt med {name}. Kontrollera adressen och API-nyckeln.",
            f"Couldn't reach {name}. Check the address and the API key."))
    return url, token, s, lang


@router.post("/services/{kind}/options")
async def arr_options(kind: Arr, body: ArrIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Checks the connection and gives the quality profiles, root folders and tags to choose from."""
    url, token, _, _ = await _arr_target(kind, body, db, user)
    m = _module(kind)
    profiles = await m.get_quality_profiles(url, token)
    folders = await m.get_root_folders(url, token)
    tags = await m.get_tags(url, token)
    await db.commit()
    return {
        "quality_profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
        "root_folders": [{"path": f.get("path")} for f in folders if f.get("path")],
        "tags": [{"id": t.get("id"), "label": t.get("label")} for t in tags],
    }


@router.post("/services/{kind}")
async def save_arr(kind: Arr, body: ArrIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    url, token, s, _ = await _arr_target(kind, body, db, user)
    setattr(s, f"{kind}_url", url)
    setattr(s, f"{kind}_token", token)
    setattr(s, f"{kind}_quality_profile", body.quality_profile)
    setattr(s, f"{kind}_root_folder", body.root_folder or None)
    setattr(s, f"{kind}_tags", body.tags or None)
    if kind == "sonarr" and body.season_folder is not None:
        s.sonarr_season_folder = body.season_folder
    await db.commit()
    return _arr_out(s, kind)


@router.delete("/services/{kind}")
async def delete_arr(kind: Arr, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    s = await _user_settings(db, user.id)
    for field in ("url", "token", "quality_profile", "root_folder", "tags"):
        setattr(s, f"{kind}_{field}", None)
    await db.commit()
    return _arr_out(s, kind)
