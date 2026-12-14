import asyncio
import logging
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

from db import get_db
from models.lists import List as ListModel, ListItem
from models.media import Media
from models.base import MediaType
from dependencies import get_current_user_or_api_key
from models.users import User
from routers.media import enrich_with_state
from core.enrichment import is_unmapped_tvdb_episode, create_media_safely, get_or_create_tvdb_series_media
from core.identity import find_media, find_show
from core.native_watchlist import get_or_create_watchlist

logger = logging.getLogger(__name__)

router = APIRouter()


class ListItemAdd(BaseModel):
    # Any one of media_id / tmdb_id / tvdb_id identifies the item. Creating a
    # row that doesn't exist yet still needs a tmdb_id (it is fetched from
    # TMDB); a TVDB-only episode always exists locally already.
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    media_id: Optional[int] = None
    media_type: MediaType
    season_number: Optional[int] = None


def _format_list(lst: ListModel) -> dict:
    preview_posters: list[dict] = []
    for item in sorted(lst.items, key=lambda x: (x.sort_order, x.added_at)):
        if len(preview_posters) >= 3:
            break
        try:
            poster = item.media.poster_path
            if not poster and item.media.show:
                poster = item.media.show.poster_path
            if poster:
                preview_posters.append({"url": poster, "adult": item.media.adult})
        except Exception:
            pass
    return {
        "id": lst.id,
        "name": lst.name,
        "description": lst.description,
        "privacy_level": lst.privacy_level,
        "is_watchlist": lst.is_watchlist,
        "item_count": len(lst.items),
        "created_at": lst.created_at.isoformat(),
        "updated_at": lst.updated_at.isoformat(),
        "preview_posters": preview_posters,
    }


def _format_item(item: ListItem) -> dict:
    media = item.media
    data: dict = {
        "id": item.id,
        "list_id": item.list_id,
        "added_at": item.added_at.isoformat(),
        "sort_order": item.sort_order,
        "notes": item.notes,
        "media": {
            "id": media.id,
            "tmdb_id": media.tmdb_id, "tvdb_id": media.tvdb_id, "imdb_id": media.imdb_id,
            "type": media.media_type,
            "title": media.title,
            "poster_path": media.poster_path,
            "backdrop_path": media.backdrop_path,
            "release_date": media.release_date,
            "tmdb_rating": media.tmdb_rating,
            "season_number": item.season_number if item.season_number is not None else media.season_number,
            "episode_number": media.episode_number,
            "adult": media.adult,
            "library": None,
            "in_library": False,
            "tvdb_sourced": is_unmapped_tvdb_episode(media),
        },
    }
    # Note: media.show is only populated for episode rows (via Media.show_id). A
    # season list item's media is the show's own Media row, so show_title/etc.
    # can't come from a relationship here - callers attach that separately by
    # looking up ShowModel from media.tmdb_id (see _attach_season_show_info).
    if media.media_type == MediaType.episode and media.show:
        data["media"]["show_title"] = media.show.title
        data["media"]["show_poster_path"] = media.show.poster_path
        data["media"]["show_tmdb_id"] = media.show.tmdb_id
        data["media"]["show_tvdb_id"] = media.show.tvdb_id
    return data


async def _attach_season_show_info(db: AsyncSession, media: dict) -> None:
    """Fill in show_title/show_poster_path/show_tvdb_id for a single season media
    dict - mirrors the batched version in get_list() for the single-item response
    add_list_item() returns."""
    if media.get("season_number") is None or not (media.get("tmdb_id") or media.get("tvdb_id")):
        return
    show = await find_show(db, tmdb_id=media.get("tmdb_id"), tvdb_id=media.get("tvdb_id"))
    if show:
        media["show_title"] = show.title
        media["show_poster_path"] = show.poster_path
        media["show_tmdb_id"] = show.tmdb_id
        media["show_tvdb_id"] = show.tvdb_id


@router.get("/watchlist")
async def get_watchlist(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """The user's native watchlist, created on first use. Its id works with
    every /lists/{list_id} endpoint; adds and removals there are pushed to
    each service with watchlist push enabled."""
    watchlist = await get_or_create_watchlist(db, current_user.id)
    await db.commit()
    result = await db.execute(
        select(ListModel)
        .options(selectinload(ListModel.items).selectinload(ListItem.media).selectinload(Media.show))
        .where(ListModel.id == watchlist.id)
    )
    return _format_list(result.scalar_one())


# Remote list imports run as background jobs: the POST validates the source,
# creates (or reuses) the local list and returns it right away together with an
# "import" job, and the items are resolved and added in batches while the client
# polls GET /lists/import/jobs/{job_id}. Jobs live in memory (the list itself is
# committed first and filled incrementally, so a restart just leaves it partial
# and re-importing the same source tops it up).
_IMPORT_DEFAULT_MAX_ITEMS = 10000
_IMPORT_CHUNK = 8
_IMPORT_JOB_TTL_SECONDS = 3600
_IMPORT_JOBS: dict[str, dict] = {}
_IMPORT_TASKS: set[asyncio.Task] = set()


_TMDB_LIST_PAGE_SIZE = 20


# TVDB's list-extended call isn't paginated (one request returns every
# entity), but each entity costs an additional TVDB call to resolve its TMDB
# cross-id, so those run bounded-concurrently inside the background job.
_TVDB_LIST_IMPORT_CONCURRENCY = 8


# IMDb returns cursor-paginated pages; the first one is fetched up front (it
# carries the list name), the rest while the background job runs.
_IMDB_LIST_IMPORT_PAGE_SIZE = 100
_IMDB_LIST_IMPORT_CONCURRENCY = 8


@router.post("/{list_id}/items", status_code=201)
async def add_list_item(
    list_id: int,
    body: ListItemAdd,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    list_result = await db.execute(
        select(ListModel).where(ListModel.id == list_id, ListModel.user_id == current_user.id)
    )
    lst = list_result.scalar_one_or_none()
    if not lst:
        raise HTTPException(status_code=404, detail="List not found")

    if body.season_number is not None and body.media_type != MediaType.series:
        raise HTTPException(status_code=400, detail="season_number is only valid for media_type=series")

    media = await find_media(
        db, body.media_type,
        media_id=body.media_id, tmdb_id=body.tmdb_id, tvdb_id=body.tvdb_id,
        load_show=True,
    )

    from routers.media import get_user_tmdb_key
    from core import tmdb

    api_key = await get_user_tmdb_key(db, current_user.id)

    if not media and not body.tmdb_id and body.tvdb_id and body.media_type == MediaType.series:
        # A TheTVDB-only show has no TMDB record to fetch; its series row is
        # built from the local Show (created by its show page).
        media = await get_or_create_tvdb_series_media(db, body.tvdb_id)
        if media is None:
            raise HTTPException(status_code=404, detail="Show not found locally; open its show page first so it can be created from TheTVDB")

    if not media and not body.tmdb_id:
        raise HTTPException(status_code=404, detail="Media not found")
    if not media:
        try:
            if body.media_type == MediaType.movie:
                data = await tmdb.get_movie(body.tmdb_id, api_key=api_key)
                media, _created = await create_media_safely(
                    db, body.tmdb_id, MediaType.movie,
                    title=data.get("title", "Unknown"),
                    poster_path=tmdb.poster_url(data.get("poster_path")),
                    backdrop_path=tmdb.poster_url(data.get("backdrop_path"), size="w1280"),
                    release_date=data.get("release_date"),
                    tmdb_rating=data.get("vote_average"),
                    overview=data.get("overview"),
                    adult=data.get("adult", False),
                )
            elif body.media_type == MediaType.person:
                data = await tmdb.get_person(body.tmdb_id, api_key=api_key)
                media, _created = await create_media_safely(
                    db, body.tmdb_id, MediaType.person,
                    title=data.get("name", "Unknown"),
                    poster_path=tmdb.poster_url(data.get("profile_path"), size="w185"),
                    overview=data.get("biography"),
                )
            else:
                data = await tmdb.get_show(body.tmdb_id, api_key=api_key)
                media, _created = await create_media_safely(
                    db, body.tmdb_id, MediaType.series,
                    title=data.get("name", "Unknown"),
                    poster_path=tmdb.poster_url(data.get("poster_path")),
                    backdrop_path=tmdb.poster_url(data.get("backdrop_path"), size="w1280"),
                    release_date=data.get("first_air_date"),
                    tmdb_rating=data.get("vote_average"),
                    overview=data.get("overview"),
                    adult=data.get("adult", False),
                )
        except Exception as e:
            raise HTTPException(status_code=404, detail=f"Media not found: {e}")
    elif body.tmdb_id and not media.adult and body.media_type in (MediaType.movie, MediaType.series):
        # Existing record may pre-date the adult flag — refresh from TMDB
        try:
            if body.media_type == MediaType.movie:
                data = await tmdb.get_movie(body.tmdb_id, api_key=api_key)
            else:
                data = await tmdb.get_show(body.tmdb_id, api_key=api_key)
            if data.get("adult", False):
                media.adult = True
        except Exception:
            pass

    if body.season_number is not None:
        season_show_tmdb_id = body.tmdb_id or media.tmdb_id
        if season_show_tmdb_id:
            try:
                await tmdb.get_season(season_show_tmdb_id, body.season_number, api_key=api_key)
            except Exception:
                raise HTTPException(status_code=404, detail="Season not found")
        elif not media.tvdb_id:
            raise HTTPException(status_code=404, detail="Season not found")

    season_key = func.coalesce(ListItem.season_number, -1)
    existing = await db.execute(
        select(ListItem).where(
            ListItem.list_id == list_id,
            ListItem.media_id == media.id,
            season_key == (body.season_number if body.season_number is not None else -1),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Item already in list")

    item = ListItem(list_id=list_id, media_id=media.id, season_number=body.season_number)
    db.add(item)
    await db.commit()


    item_result = await db.execute(
        select(ListItem)
        .options(selectinload(ListItem.media).selectinload(Media.show))
        .where(
            ListItem.list_id == list_id,
            ListItem.media_id == media.id,
            season_key == (body.season_number if body.season_number is not None else -1),
        )
    )
    formatted = _format_item(item_result.scalar_one())
    await _attach_season_show_info(db, formatted["media"])
    await enrich_with_state(db, current_user.id, [formatted["media"]])
    return formatted


@router.delete("/{list_id}/items/{item_id}")
async def remove_list_item(
    list_id: int,
    item_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    result = await db.execute(
        select(ListItem)
        .options(selectinload(ListItem.media))
        .join(ListModel, ListModel.id == ListItem.list_id)
        .where(
            ListItem.id == item_id,
            ListItem.list_id == list_id,
            ListModel.user_id == current_user.id,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    list_result = await db.execute(
        select(ListModel).where(ListModel.id == list_id)
    )
    lst = list_result.scalar_one_or_none()
    media = item.media
    season_number = item.season_number

    await db.delete(item)
    await db.commit()


    return {"message": "Item removed"}
