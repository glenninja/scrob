"""Scrob Mobile – Shelf and History (phase 3). Fork-only file (branch mobil).

- GET /mobile/shelf: what I have on the NAS (in Jellyfin) and what I have put in
  the watchlist, as small items (Y1–Y3). Filtering and sorting happen on the phone,
  so the response includes what is needed for every sort order.
- GET /mobile/history/watched: what I have watched but do not have on the NAS,
  movies and series, most recently watched first. Shown under Watched in History.
- GET /mobile/history?until=YYYY-MM-DD: a timeline per day where episodes watched
  in a row become one row (D1), and one poster per day for the calendar (D2). The
  calendar shows five weeks back and ends today (or on until). Days are counted
  in Swedish time.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.mobile_i18n import pick, user_language
from core.native_watchlist import get_watchlist
from core.translations import get_media_translations, get_show_translations, get_user_metadata_language
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.collection import Collection
from models.events import WatchEvent
from models.lists import ListItem
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User

router = APIRouter()

TZ = ZoneInfo("Europe/Stockholm")
UTC = ZoneInfo("UTC")


# ── Pure logic (tested in tests/test_mobile_shelf.py) ────────────────────────

def year_of(date_str: str | None) -> int | None:
    return int(date_str[:4]) if date_str and date_str[:4].isdigit() else None


def local(utc_naive: datetime) -> datetime:
    """The backend stores naive UTC; days and times of day are shown in Swedish time."""
    return utc_naive.replace(tzinfo=UTC).astimezone(TZ)


WEEKS = 5


def _parse_date(text: str, lang: str = "sv") -> date:
    """YYYY-MM-DD as a date; anything else gives 422."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(*map(int, m.groups()))
        except ValueError:
            pass
    raise HTTPException(status_code=422, detail=pick(lang, "till ska vara YYYY-MM-DD", "until must be YYYY-MM-DD"))


def window(until: str | None, today: date, lang: str = "sv") -> tuple[date, date]:
    """The calendar's window: from the Monday four weeks before until's week, up to and including until.

    Without until it is today. A date after today becomes today; the future has no history.
    """
    end = min(_parse_date(until, lang), today) if until else today
    monday = end - timedelta(days=end.weekday())
    return monday - timedelta(weeks=WEEKS - 1), end


def episode_text(season: int | None, numbers: list[int], lang: str = "sv") -> str:
    """[5, 6, 7, 8] -> "Säsong 2, avsnitt 5–8"; [3] -> "Säsong 2, avsnitt 3"; [1, 3] -> "avsnitt 1 och 3".
    English: "Season 2, episodes 5–8", "Season 2, episode 3", "episodes 1 and 3"."""
    n = sorted(set(numbers))
    if lang == "en":
        base = f"Season {season}, " if season is not None else ""
        if not n:
            return base.rstrip(", ")
        if len(n) == 1:
            return f"{base}episode {n[0]}"
        if n == list(range(n[0], n[-1] + 1)):
            return f"{base}episodes {n[0]}–{n[-1]}"
        return f"{base}episodes {', '.join(map(str, n[:-1]))} and {n[-1]}"
    base = f"Säsong {season}, " if season is not None else ""
    if not n:
        return base.rstrip(", ")
    if len(n) == 1:
        return f"{base}avsnitt {n[0]}"
    if n == list(range(n[0], n[-1] + 1)):
        return f"{base}avsnitt {n[0]}–{n[-1]}"
    return f"{base}avsnitt {', '.join(map(str, n[:-1]))} och {n[-1]}"


def merge_rows(events: list[dict], lang: str = "sv") -> list[dict]:
    """D1: events in time order (most recent first) -> rows where consecutive episodes
    of the same series and season become one row."""
    rows: list[dict] = []
    for h in events:
        prev = rows[-1] if rows else None
        if (
            h["type"] == "episode" and prev and prev["type"] == "episode"
            and prev["show_id"] == h["show_id"] and prev["season"] == h["season"]
        ):
            prev["episodes"].append(h["episode"])
            prev["first_time"] = h["time"]  # the earliest time in the row
            continue
        row = dict(h)
        if h["type"] == "episode":
            row["episodes"] = [row.pop("episode")]
        row["first_time"] = h["time"]
        rows.append(row)
    for r in rows:
        if r["type"] == "episode":
            r["text"] = episode_text(r["season"], r["episodes"], lang)
    return rows


# ── Shelf ────────────────────────────────────────────────────────────────────

def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _latest(a: str | None, b: str | None) -> str | None:
    return max(filter(None, (a, b)), default=None)


def _earliest(a: str | None, b: str | None) -> str | None:
    return min(filter(None, (a, b)), default=None)


def still_in_watchlist(p: dict) -> bool:
    """In the watchlist and not already watched. A watched movie is not shown under the
    watchlist (like Ready to Watch on Home); a series stays, since it may be in progress."""
    return bool(p["in_watchlist"] and not (p["type"] == "movie" and p["last_watched_at"]))


def on_shelf(p: dict) -> bool:
    """The Shelf is what I have on the NAS; the watchlist is a filter of its own there."""
    return bool(p["in_jellyfin"] or still_in_watchlist(p))


def watched_only(p: dict) -> bool:
    """Watched in History: watched at some point, but not on the NAS."""
    return bool(p["last_watched_at"] and not p["in_jellyfin"])


def _rating_key(p: dict) -> tuple[str, int] | None:
    """(media_type, tmdb_id) in the rating cache for what is still in the watchlist, otherwise None."""
    if not still_in_watchlist(p) or not p.get("tmdb_id"):
        return None
    return ("movie" if p["type"] == "movie" else "show", p["tmdb_id"])


def set_ratings(titles: list[dict], cache: dict[tuple[str, int], dict | None]) -> list[tuple[str, int]]:
    """Puts IMDb, critics and audience (cache: (media_type, tmdb_id) -> sanitized ratings) on what
    is in the watchlist, so that the Shelf can be sorted by them. Returns what is missing from the cache."""
    from routers.mobile_explore import external_ratings_out
    missing: list[tuple[str, int]] = []
    for p in titles:
        key = _rating_key(p)
        if key is None:
            continue
        row = cache.get(key)
        p["ratings"] = external_ratings_out(row)
        if row is None and key not in missing:
            missing.append(key)
    return missing


# Keeps the background tasks around until they are done, otherwise they can be garbage collected halfway.
_rating_tasks: set = set()


async def _ratings_for_watchlist(db: AsyncSession, uid: int, titles: list[dict]) -> None:
    """The ratings for the watchlist from the cache. What is missing is fetched in the background (a few at
    a time, MDBList has a daily quota), so the next visit has more."""
    from core import external_ratings
    from models.external_rating import ExternalRating
    from routers.mobile_explore import MAX_RATING_FETCHES, _fetch_ratings_in_background

    ids_per_type: dict[str, list[int]] = {"movie": [], "show": []}
    for mt, tmdb_id in filter(None, map(_rating_key, titles)):
        ids_per_type[mt].append(tmdb_id)
    cache: dict[tuple[str, int], dict | None] = {}
    for mt, ids in ids_per_type.items():
        for i in range(0, len(ids), 2000):
            for r in (await db.execute(
                select(ExternalRating).where(ExternalRating.media_type == mt, ExternalRating.tmdb_id.in_(ids[i:i + 2000]))
            )).scalars().all():
                cache[(r.media_type, r.tmdb_id)] = external_ratings.sanitize(r.ratings)
    missing = set_ratings(titles, cache)[:MAX_RATING_FETCHES]
    api_key = await external_ratings.resolve_api_key(db, uid) if missing else None
    if api_key:
        t = asyncio.get_running_loop().create_task(_fetch_ratings_in_background(api_key, missing))
        _rating_tasks.add(t)
        t.add_done_callback(_rating_tasks.discard)


@router.get("/shelf")
async def shelf(
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.mobile_watchlist import schedule_cleanup
    schedule_cleanup(background, current_user.id)
    titles = [p for p in await _items(db, current_user.id) if on_shelf(p)]
    await _ratings_for_watchlist(db, current_user.id, titles)
    return {"titles": titles}


@router.get("/history/watched")
async def history_watched(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    titles = sorted((p for p in await _items(db, current_user.id) if watched_only(p)),
                    key=lambda p: p["last_watched_at"] or "", reverse=True)
    return {"titles": titles}


def _id_text(tmdb_id: int | None, tvdb_id: int | None) -> str:
    """What a title is merged on: the TMDB id first, otherwise the TVDB id."""
    if tmdb_id:
        return f"t{tmdb_id}"
    if tvdb_id:
        return f"v{tvdb_id}"
    return ""


async def _items(db: AsyncSession, uid: int) -> list[dict]:
    """Everything I have watched, have in Jellyfin or have put in the watchlist, one item per title."""
    lang = await get_user_metadata_language(db, uid)
    items: dict[tuple[str, str], dict] = {}

    def item(type_: str, tmdb_id: int | None, tvdb_id: int | None, title: str, year: int | None, poster: str | None) -> dict | None:
        key = (type_, _id_text(tmdb_id, tvdb_id))
        if not key[1]:
            return None
        if key not in items:
            items[key] = {
                "type": type_, "tmdb_id": tmdb_id, "tvdb_id": tvdb_id, "title": title, "year": year, "poster": poster,
                "last_watched_at": None, "added_at": None, "my_rating": None, "in_jellyfin": False, "in_watchlist": False,
                "watchlist_added_at": None, "ratings": None,
            }
        return items[key]

    # Watched movies
    movies = (await db.execute(
        select(Media, func.max(WatchEvent.watched_at), func.min(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, WatchEvent.completed == True, Media.media_type == MediaType.movie)  # noqa: E712
        .group_by(Media.id)
    )).all()
    movie_tr = await get_media_translations(db, [m.id for m, _, _ in movies], lang) if lang and movies else {}
    for m, latest, earliest in movies:
        t = movie_tr.get(m.id) or {}
        p = item("movie", m.tmdb_id, m.tvdb_id, t.get("title") or m.title, year_of(m.release_date), t.get("poster_path") or m.poster_path)
        if p:
            p["last_watched_at"] = _latest(p["last_watched_at"], _iso(latest))
            p["added_at"] = _earliest(p["added_at"], _iso(earliest))

    # Watched series (at least one episode)
    series = (await db.execute(
        select(Show, func.max(WatchEvent.watched_at), func.min(WatchEvent.watched_at))
        .join(Media, Media.show_id == Show.id)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, WatchEvent.completed == True)  # noqa: E712
        .group_by(Show.id)
    )).all()
    series_tr = await get_show_translations(db, [s.id for s, _, _ in series], lang) if lang and series else {}
    for s, latest, earliest in series:
        t = series_tr.get(s.id) or {}
        p = item("series", s.tmdb_id, s.tvdb_id, t.get("title") or s.title, year_of(s.first_air_date), t.get("poster_path") or s.poster_path)
        if p:
            p["last_watched_at"] = _latest(p["last_watched_at"], _iso(latest))
            p["added_at"] = _earliest(p["added_at"], _iso(earliest))

    # In Jellyfin (the collection): movies directly, episodes count towards their series
    for m, show, added_at in (await db.execute(
        select(Media, Show, func.min(Collection.added_at))
        .join(Collection, Collection.media_id == Media.id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(Collection.user_id == uid)
        .group_by(Media.id, Show.id)
    )).all():
        if m.media_type == MediaType.movie:
            p = item("movie", m.tmdb_id, m.tvdb_id, m.title, year_of(m.release_date), m.poster_path)
        elif show is not None:
            p = item("series", show.tmdb_id, show.tvdb_id, show.title, year_of(show.first_air_date), show.poster_path)
        else:
            continue
        if p:
            p["in_jellyfin"] = True
            p["added_at"] = _earliest(p["added_at"], _iso(added_at))

    # Watchlist
    wl = await get_watchlist(db, uid)
    if wl:
        for m, added_at in (await db.execute(
            select(Media, ListItem.added_at).join(ListItem, ListItem.media_id == Media.id)
            .where(ListItem.list_id == wl.id, ListItem.season_number.is_(None))
        )).all():
            if m.media_type not in (MediaType.movie, MediaType.series):
                continue
            type_ = "movie" if m.media_type == MediaType.movie else "series"
            p = item(type_, m.tmdb_id, m.tvdb_id, m.title, year_of(m.release_date), m.poster_path)
            if p:
                p["in_watchlist"] = True
                p["watchlist_added_at"] = _latest(p["watchlist_added_at"], _iso(added_at))
                if not p["last_watched_at"]:
                    p["added_at"] = _latest(p["added_at"], _iso(added_at))

    # My ratings on movies and whole series
    for mt, tmdb_id, tvdb_id, rating in (await db.execute(
        select(Media.media_type, Media.tmdb_id, Media.tvdb_id, Rating.rating)
        .join(Rating, Rating.media_id == Media.id)
        .where(Rating.user_id == uid, Rating.season_number.is_(None), Media.media_type.in_([MediaType.movie, MediaType.series]))
    )).all():
        type_ = "movie" if mt == MediaType.movie else "series"
        p = items.get((type_, _id_text(tmdb_id, tvdb_id)))
        if p:
            p["my_rating"] = rating

    return sorted(items.values(), key=lambda p: p["last_watched_at"] or p["added_at"] or "", reverse=True)


# ── History ──────────────────────────────────────────────────────────────────

def _utc_naive(day: date) -> datetime:
    """Midnight Swedish time on that day, as naive UTC (the way times are stored)."""
    return datetime(day.year, day.month, day.day, tzinfo=TZ).astimezone(UTC).replace(tzinfo=None)


def mark_season_finale(row: dict, show, ratings: dict[tuple[int, int], float]) -> None:
    """A row that holds the last episode of a season that has fully aired gets the
    season's rating button: season_finale and my season_rating (None if not rated)."""
    from routers.mobile_home import season_fully_aired
    season = row.get("season")
    if show is None or not show.tmdb_id or not season:
        return
    count = season_fully_aired(show, season)
    if count and count in row["episodes"]:
        row["season_finale"] = True
        row["season_rating"] = ratings.get((show.tmdb_id, season))


async def _season_ratings(db: AsyncSession, user_id: int, shows: list) -> dict[tuple[int, int], float]:
    """(tmdb_id, season) -> my rating, for the seasons of these series. Season ratings
    sit on the series' Media row (media_type series)."""
    tmdb_ids = [s.tmdb_id for s in shows if s.tmdb_id]
    if not tmdb_ids:
        return {}
    return {
        (tmdb_id, sn): r for tmdb_id, sn, r in (await db.execute(
            select(Media.tmdb_id, Rating.season_number, Rating.rating)
            .join(Rating, Rating.media_id == Media.id)
            .where(
                Rating.user_id == user_id,
                Media.media_type == MediaType.series,
                Media.tmdb_id.in_(tmdb_ids),
                Rating.season_number.isnot(None),
                Rating.episode_order.is_(None),
            )
        )).all() if r is not None
    }


@router.get("/history")
async def history(
    until: str | None = Query(None, max_length=10),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    uid = current_user.id
    today = datetime.now(TZ).date()
    ui = await user_language(db, uid)  # the app's language (lang below is TMDB's metadata language)
    start, last = window(until, today, ui)
    lang = await get_user_metadata_language(db, uid)

    rows = (await db.execute(
        select(WatchEvent.watched_at, Media, Show)
        .join(Media, Media.id == WatchEvent.media_id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(
            WatchEvent.user_id == uid,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= _utc_naive(start),
            WatchEvent.watched_at < _utc_naive(last + timedelta(days=1)),
            Media.media_type.in_([MediaType.movie, MediaType.episode]),
        )
        .order_by(WatchEvent.watched_at.desc())
    )).all()

    movie_ids = [m.id for _, m, _ in rows if m.media_type == MediaType.movie]
    show_ids = list({s.id for _, _, s in rows if s is not None})
    movie_tr = await get_media_translations(db, movie_ids, lang) if lang and movie_ids else {}
    series_tr = await get_show_translations(db, show_ids, lang) if lang and show_ids else {}
    ratings = {
        mid: r for mid, r in (await db.execute(
            select(Rating.media_id, Rating.rating).where(
                Rating.user_id == uid, Rating.media_id.in_(movie_ids), Rating.season_number.is_(None),
            )
        )).all()
    } if movie_ids else {}

    shows = {s.id: s for _, _, s in rows if s is not None}
    season_ratings = await _season_ratings(db, uid, list(shows.values()))

    per_day: dict[str, list[dict]] = {}
    minutes = 0
    episodes_per_show: dict[int, int] = {}
    for watched_at, m, s in rows:
        if watched_at is None:
            continue
        lt = local(watched_at)
        if m.media_type == MediaType.movie:
            t = movie_tr.get(m.id) or {}
            h = {
                "type": "movie", "tmdb_id": m.tmdb_id, "title": t.get("title") or m.title,
                "poster": t.get("poster_path") or m.poster_path, "year": year_of(m.release_date),
                "my_rating": ratings.get(m.id), "rating_target": {"media_type": "movie", "media_id": m.id, "tmdb_id": m.tmdb_id},
            }
        elif s is not None:
            t = series_tr.get(s.id) or {}
            h = {
                "type": "episode", "show_id": s.id, "tmdb_id": s.tmdb_id, "tvdb_id": s.tvdb_id,
                "title": t.get("title") or s.title, "poster": t.get("poster_path") or s.poster_path,
                "season": m.season_number, "episode": m.episode_number,
            }
        else:
            continue
        minutes += m.runtime or 0
        if s is not None:
            episodes_per_show[s.id] = episodes_per_show.get(s.id, 0) + 1
        h["time"] = lt.strftime("%H:%M" if ui == "en" else "%H.%M")
        per_day.setdefault(lt.date().isoformat(), []).append(h)

    days = [{"date": d, "rows": merge_rows(h, ui)} for d, h in sorted(per_day.items(), reverse=True)]
    for d in days:
        for r in d["rows"]:
            if r["type"] == "episode":
                mark_season_finale(r, shows.get(r["show_id"]), season_ratings)
    top = max(episodes_per_show.items(), key=lambda kv: kv[1], default=None)
    top_title = None
    if top and top[1] >= 2:
        t = series_tr.get(top[0]) or {}
        top_title = t.get("title") or shows[top[0]].title
    # D2: the poster of the most recently watched title per day
    calendar = {d["date"]: d["rows"][0]["poster"] for d in days if d["rows"]}
    # Paging: five weeks back, or forward but never past today.
    next_ = None
    if last < today:
        next_ = min(last + timedelta(weeks=WEEKS), today).isoformat()
    return {
        "from": start.isoformat(),
        "until": last.isoformat(),
        "today": today.isoformat(),
        "previous": (start - timedelta(days=1)).isoformat(),
        "next": next_,
        "days": days,
        "calendar": calendar,
        "totals": {
            "movies": sum(1 for _, m, _ in rows if m.media_type == MediaType.movie),
            "episodes": sum(1 for _, m, _ in rows if m.media_type == MediaType.episode),
            # Time watched (from TMDB's runtimes; 0 when they are missing) and the series watched most.
            "minutes": minutes,
            "top": top_title,
        },
    }
