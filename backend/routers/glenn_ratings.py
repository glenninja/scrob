"""glenn fork: several rating sources per title for the poster rating foot.

Upstream's /external-ratings/map returns one source (the user's choice). The
rating foot under posters shows IMDb, Rotten Tomatoes critics and audience
together, so this returns every cached title with all three in one request.
Values come from the same external_ratings cache; nothing new is fetched here.
"""
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.ext.asyncio import AsyncSession

from core import external_ratings
from core.timeutil import utcnow
from db import get_db
from dependencies import get_current_user
from models.external_rating import ExternalRating
from models.users import User, UserSettings

router = APIRouter()

FOOT_SOURCES = ("imdb", "tomatometer", "popcornmeter")

# What the foot may show, and the default per device. Stored per user in
# user_settings.preferences["glenn_foot"] (a JSONB column upstream leaves
# unused), so no migration is needed and the choice follows the account.
FOOT_ITEMS = ("tmdb", "imdb", "critics", "audience", "mine")
FOOT_DEFAULT = {"desktop": ["imdb", "critics", "audience", "mine"], "mobile": ["imdb", "critics", "mine"]}


def _clean(items: Optional[list], fallback: list[str]) -> list[str]:
    if items is None:
        return list(fallback)
    return [i for i in FOOT_ITEMS if i in items]


async def _foot_prefs(db: AsyncSession, user_id: int) -> dict[str, list[str]]:
    prefs = (await db.execute(select(UserSettings.preferences).where(UserSettings.user_id == user_id))).scalar_one_or_none()
    saved = (prefs or {}).get("glenn_foot") or {}
    return {d: _clean(saved.get(d), FOOT_DEFAULT[d]) for d in FOOT_DEFAULT}


class FootPrefs(BaseModel):
    desktop: Optional[list[str]] = None
    mobile: Optional[list[str]] = None


@router.get("/foot")
async def get_foot_prefs(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    return await _foot_prefs(db, current_user.id)


@router.put("/foot")
async def put_foot_prefs(body: FootPrefs, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    settings = (await db.execute(select(UserSettings).where(UserSettings.user_id == current_user.id))).scalar_one_or_none()
    if not settings:
        settings = UserSettings(user_id=current_user.id)
        db.add(settings)
    prefs = dict(settings.preferences or {})
    current = await _foot_prefs(db, current_user.id)
    for device in FOOT_DEFAULT:
        value = getattr(body, device)
        if value is not None:
            current[device] = _clean(value, FOOT_DEFAULT[device])
    prefs["glenn_foot"] = current
    settings.preferences = prefs
    flag_modified(settings, "preferences")
    await db.commit()
    return current


@router.get("/map")
async def get_foot_map(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """{"has_api_key", "values": {"m123": {"imdb": 8.4, "tomatometer": 94}}, "stale": [...]}.

    A key present in values was fetched; a source missing inside it means
    MDBList has no score for that source. Keys absent altogether are unknown and
    the browser fetches them when their poster becomes visible.
    """
    api_key = await external_ratings.resolve_api_key(db, current_user.id)
    if not api_key:
        return {"has_api_key": False, "values": {}, "stale": []}
    show = await _foot_prefs(db, current_user.id)
    now = utcnow()
    rows = (await db.execute(
        select(ExternalRating.media_type, ExternalRating.tmdb_id, ExternalRating.ratings, ExternalRating.fetched_at)
        .where(ExternalRating.fetched_at >= now - external_ratings.KEEP_FOR)
    )).all()
    values: dict[str, dict[str, float]] = {}
    stale: list[str] = []
    for media_type, tmdb_id, ratings, fetched_at in rows:
        key = ("m" if media_type == "movie" else "s") + str(tmdb_id)
        entry: dict[str, float] = {}
        for source in FOOT_SOURCES:
            value = ((ratings or {}).get(source) or {}).get("value")
            if value is not None:
                entry[source] = value
        values[key] = entry
        if now - fetched_at >= external_ratings.FRESH_FOR:
            stale.append(key)
    return {"has_api_key": True, "values": values, "stale": stale, "show": show}
