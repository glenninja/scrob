"""glenn fork: several rating sources per title for the poster rating foot.

Upstream's /external-ratings/map returns one source (the user's choice). The
rating foot under posters shows IMDb, Rotten Tomatoes critics and audience
together, so this returns every cached title with all three in one request.
Values come from the same external_ratings cache; nothing new is fetched here.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core import external_ratings
from core.timeutil import utcnow
from db import get_db
from dependencies import get_current_user
from models.external_rating import ExternalRating
from models.users import User

router = APIRouter()

FOOT_SOURCES = ("imdb", "tomatometer", "popcornmeter")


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
    return {"has_api_key": True, "values": values, "stale": stale}
