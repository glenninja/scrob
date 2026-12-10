"""Scrob Mobile – Home (phase 1). Fork-only file (branch mobil in glenninja/scrob).

One combined call for the start tab, so that the page only needs one request:

- just_watched: the rating queue (H1, R3), always on top. Movies and whole
  seasons finished in the last week that have no rating.
- new: New Since Last Visit. What has been released in the last two weeks of
  what is monitored in Sonarr and Radarr, with status (jellyfin/downloading/
  missing). Without Sonarr/Radarr: new episodes in Jellyfin of series I have
  watched and movies from the watchlist.
- continue: series and started movies watched in the last two weeks.
- ready: what is in the watchlist and available in Jellyfin.
- upcoming: upcoming episodes in the next week, from Scrob's calendar cache.
- order: the sections above (except just_watched) with the most new things
  since the previous visit first. last_visit is the previous visit; it is
  stored in preferences.

Skipped titles are stored in user_settings.preferences["mobile"]["rating_skipped"],
so that no migrations of our own are needed. The rating itself is set with POST /ratings.

Stored settings used to live under preferences["mobil"] with Swedish keys and
values. They are moved to preferences["mobile"] once, in _read_mobile and
_write_mobile (see migrate_mobile_preferences).
"""

import asyncio
import copy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from core import mobile_sources
from core.mobile_i18n import language_of, pick
from core.native_watchlist import get_watchlist
from core.rewatch import capped_season_episode_counts
from core.timeutil import utcnow
from core.translations import get_media_translations, get_show_translations, get_user_metadata_language
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.collection import Collection
from models.connections import MediaServerConnection
from models.events import WatchEvent
from models.lists import ListItem
from models.media import Media
from models.playback_progress import PlaybackProgress
from models.ratings import Rating
from models.show import Show
from models.users import User, UserSettings

router = APIRouter()

JUST_WATCHED_DAYS = 7
MAX_SKIPPED = 500
MAX_READY = 40
ACTIVE_DAYS = 14      # Continue: watched something in the last two weeks
NEW_DAYS = 14         # New Since Last Visit: released in the last two weeks
UPCOMING_DAYS = 7     # Coming Soon: the next week
SESSION_MINUTES = 30  # visits within half an hour count as the same visit


# ── Pure logic (tested in tests/test_mobile_home.py) ─────────────────────────

def movie_key(media_id: int) -> str:
    return f"movie:{media_id}"


def season_key(show_id: int, season: int) -> str:
    return f"season:{show_id}:{season}"


def _season_data(show, season: int) -> dict:
    for s in (show.tmdb_data or {}).get("seasons", []):
        if s.get("season_number") == season:
            return s
    return {}


def _year(date_str: str | None) -> int | None:
    return int(date_str[:4]) if date_str and date_str[:4].isdigit() else None


def season_fully_aired(show, season: int, today: date | None = None) -> int:
    """Number of episodes in the season if the whole season has aired, otherwise 0.

    Compares TMDB's full count with the number aired so far. A season that is
    still running (or lacks metadata) gives 0 and does not enter the queue.
    """
    if season == 0:
        return 0
    full = _season_data(show, season).get("episode_count") or 0
    if full <= 0:
        return 0
    aired = capped_season_episode_counts(show, today=today).get(season, 0)
    return full if aired >= full else 0


def season_complete(watched_episodes: set[int], count: int) -> bool:
    """All episodes 1..count are watched (at least once, at any time)."""
    return count > 0 and all(n in watched_episodes for n in range(1, count + 1))


def sort_queue(items: list[dict], skipped: set[str]) -> list[dict]:
    """Remove skipped items and sort with the most recently watched first."""
    return sorted(
        (p for p in items if p["key"] not in skipped),
        key=lambda p: p["watched_at"],
        reverse=True,
    )


def upcoming(items: list[dict], today: date, max_count: int = 10) -> list[dict]:
    """H5: the first upcoming episode per series, in date order."""
    per_series: dict = {}
    in_order = sorted(
        items, key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0),
    )
    for e in in_order:
        d = e.get("air_date")
        if not d or d < today.isoformat():
            continue
        key = e.get("show_id") or e.get("show_tmdb_id")
        if key in per_series:
            per_series[key]["count"] += 1
            continue
        per_series[key] = {
            "tmdb_id": e.get("show_tmdb_id"), "tvdb_id": e.get("show_tvdb_id"), "title": e.get("show_title") or "",
            "poster": e.get("poster_path"), "date": d, "season": e.get("season_number"),
            "episode": e.get("episode_number"), "premiere": e.get("episode_number") == 1, "count": 1,
        }
    return list(per_series.values())[:max_count]


def parse_time(value) -> datetime | None:
    """ISO time (with or without Z/offset) or datetime → naive UTC."""
    if isinstance(value, datetime):
        d = value
    elif isinstance(value, str) and value:
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(timezone.utc).replace(tzinfo=None)
    return d


def last_visit(mobile: dict, now: datetime) -> tuple[datetime | None, dict]:
    """When Home was last opened, as seen from this visit.

    A visit within SESSION_MINUTES of the previous one counts as the same
    session, so that the New dots do not disappear when you open a title and
    go back. Returns (comparison time, new values to save).
    """
    previous = parse_time(mobile.get("home_previous_visit"))
    latest = parse_time(mobile.get("home_last_visit"))
    if latest and now - latest < timedelta(minutes=SESSION_MINUTES):
        compare = previous
    else:
        compare = latest
    return compare, {"home_previous_visit": compare.isoformat() if compare else None, "home_last_visit": now.isoformat()}


def active(next_up: list[dict], now: datetime, days: int = ACTIVE_DAYS) -> list[dict]:
    """Series where something was watched in the last `days` days."""
    limit = now - timedelta(days=days)
    return [p for p in next_up if (t := parse_time(p.get("last_watched_at"))) and t >= limit]


def _poster_url(images: list[dict] | None) -> str | None:
    for b in images or []:
        if b.get("coverType") == "poster":
            return b.get("remoteUrl") or b.get("url")
    return None


def _is_new(time_: datetime | None, compare: datetime | None) -> bool:
    # The first visit (no comparison time) marks nothing as new.
    return bool(time_ and compare and time_ > compare)


def _in_queue(downloading, id_) -> tuple[float, float] | None:
    """(size, left) from the queue. downloading is a dict from mobile_sources.queue,
    or a set of ids when the size is not known."""
    if isinstance(downloading, dict):
        return downloading.get(id_)
    return (0.0, 0.0) if id_ in downloading else None


def _new_status(has_file: bool, downloading: bool) -> str:
    if has_file:
        return "jellyfin"
    if downloading:
        return "downloading"
    return "missing"


def _episode_text(card: dict, lang: str = "sv") -> str:
    if card["count"] > 1:
        return pick(lang, f"{card['count']} nya avsnitt", f"{card['count']} new episodes")
    return pick(lang, f"Säsong {card['season']}, avsnitt {card['episode']}", f"Season {card['season']}, episode {card['episode']}")


def _movie_text(year: int | None, lang: str = "sv") -> str:
    if lang == "en":
        return f"Movie from {year}" if year else "Movie"
    return f"Film från {year}" if year else "Film"


def new_from_sonarr(episodes: list[dict], downloading, watched: set[tuple], compare: datetime | None,
                    lang: str = "sv") -> list[dict]:
    """Aired episodes of monitored series, merged per series.

    watched contains ("tmdb", id, season, episode) and ("tvdb", id, season, episode).
    """
    per_series: dict = {}
    for e in sorted(episodes, key=lambda e: (e.get("seasonNumber") or 0, e.get("episodeNumber") or 0)):
        s, a = e.get("seasonNumber"), e.get("episodeNumber")
        series = e.get("series") or {}
        tmdb, tvdb = series.get("tmdbId") or None, series.get("tvdbId") or None
        if not s or a is None or not (tmdb or tvdb) or not e.get("monitored", True):
            continue
        if ("tmdb", tmdb, s, a) in watched or ("tvdb", tvdb, s, a) in watched:
            continue
        time_ = parse_time(e.get("airDateUtc"))
        key = tmdb or f"tvdb{tvdb}"
        card = per_series.get(key)
        if card is None:
            card = per_series[key] = {
                "type": "series", "tmdb_id": tmdb, "tvdb_id": tvdb, "title": series.get("title") or "",
                "poster": _poster_url(series.get("images")), "season": s, "episode": a, "count": 0,
                "time": time_, "is_new": False, "_has_file": False, "_downloading": False, "_size": 0.0, "_left": 0.0,
            }
        card["count"] += 1
        if time_ and (card["time"] is None or time_ > card["time"]):
            card["time"] = time_
        card["is_new"] = card["is_new"] or _is_new(time_, compare)
        card["_has_file"] = card["_has_file"] or bool(e.get("hasFile"))
        q = _in_queue(downloading, e.get("id"))
        if q is not None:
            card["_downloading"] = True
            card["_size"] += q[0]
            card["_left"] += q[1]
    for k in per_series.values():
        has_file, loading, size, left = k.pop("_has_file"), k.pop("_downloading"), k.pop("_size"), k.pop("_left")
        k["status"] = _new_status(has_file, loading)
        k["percent"] = mobile_sources.percent(size, left) if k["status"] == "downloading" else None
        k["text"] = _episode_text(k, lang)
    return list(per_series.values())


def new_from_radarr(
    movies: list[dict], downloading, watched: set[int], compare: datetime | None, start: datetime, now: datetime,
    lang: str = "sv",
) -> list[dict]:
    """Monitored movies released digitally or on disc between start and now."""
    out = []
    for f in movies:
        tmdb = f.get("tmdbId")
        if not tmdb or tmdb in watched or not f.get("monitored", True):
            continue
        dates = [t for t in (parse_time(f.get("digitalRelease")), parse_time(f.get("physicalRelease"))) if t and start <= t <= now]
        if not dates:
            continue
        time_ = min(dates)
        q = _in_queue(downloading, f.get("id"))
        status = _new_status(bool(f.get("hasFile")), q is not None)
        out.append({
            "type": "movie", "tmdb_id": tmdb, "tvdb_id": None, "title": f.get("title") or "",
            "poster": _poster_url(f.get("images")), "time": time_, "is_new": _is_new(time_, compare), "status": status,
            "percent": mobile_sources.percent(*q) if status == "downloading" and q else None,
            "text": _movie_text(f.get("year"), lang),
        })
    return out


def order_new(cards: list[dict], max_count: int = 12) -> list[dict]:
    """Most recently released first; the time is sent as ISO text."""
    cards = sorted(cards, key=lambda k: k.get("time") or datetime.min, reverse=True)[:max_count]
    for k in cards:
        t = k.pop("time", None)
        k["date"] = t.isoformat() if isinstance(t, datetime) else t
    return cards


def movies_in_progress(items: list[dict], now: datetime, days: int = ACTIVE_DAYS) -> list[dict]:
    """Jellyfin's started movies → {tmdb_id, progress, minutes_left, last_watched_at}."""
    from core.jellyfin import get_jellyfin_tmdb_id

    limit = now - timedelta(days=days)
    out = []
    for p in items:
        tmdb = get_jellyfin_tmdb_id(p.get("ProviderIds") or {})
        data = p.get("UserData") or {}
        last = parse_time(data.get("LastPlayedDate"))
        runtime, pos = p.get("RunTimeTicks") or 0, data.get("PlaybackPositionTicks") or 0
        if not tmdb or not last or last < limit or runtime <= 0:
            continue
        out.append({
            "tmdb_id": tmdb, "title": p.get("Name") or "", "progress": min(1.0, pos / runtime),
            "minutes_left": max(1, round((runtime - pos) / 600_000_000)), "last_watched_at": last,
        })
    return out


SECTIONS = ("new", "continue", "ready", "upcoming")


def smart_order(new_counts: dict[str, int]) -> list[str]:
    """The section with the most new things since last visit first; ties follow SECTIONS."""
    return sorted(SECTIONS, key=lambda d: (-new_counts.get(d, 0), SECTIONS.index(d)))


# ── One-time move of preferences["mobil"] → preferences["mobile"] ────────────
#
# Before the code was translated to English, everything was stored under
# preferences["mobil"] with Swedish keys and values. The move happens the first
# time the settings are read or written (no Alembic migration, see CLAUDE.md):
# reading sees the moved result straight away without saving anything, and the
# next write (_write_mobile, followed by the caller's commit) saves it under
# "mobile" and removes "mobil" in the same update. Home writes on every visit,
# so the move is saved the first time Home is opened.

_OLD_TYPES = {"film": "movie", "serie": "series"}
_OLD_KEY_PREFIXES = (("film:", "movie:"), ("serie:", "series:"), ("sasong:", "season:"))
_OLD_GENRES = {
    "aventyr": "adventure", "animerat": "animation", "komedi": "comedy", "kriminal": "crime",
    "dokumentar": "documentary", "familj": "family", "historia": "history", "skrack": "horror",
    "musik": "music", "mysterium": "mystery", "romantik": "romance", "krig": "war",
}
_OLD_THEMES = {"biograf": "cinema"}
_OLD_SOURCES = {"publik": "audience"}
_OLD_STACK_CONTROLS = {"bada": "both", "svep": "swipe", "knappar": "buttons"}
_OLD_FOR_YOU_TYPES = {"bada": "both", **_OLD_TYPES}
_OLD_CADENCES = {"dag": "day", "vecka": "week", "tvavecka": "biweek"}
_OLD_SEASON_CHOICES = {"alla": "all", "kommande": "future", "valda": "selected"}
_OLD_ACTIONS = {"begar": "request", "att_se": "watchlist", "nej": "not_interested"}
# Cached cards with Swedish field names; rebuilt on the next visit to Explore.
_DROPPED_KEYS = {"utvalt", "fordig", "fordig_test", "fordig_testhog"}


def _value(mapping: dict, v):
    """v translated with mapping; anything unknown is kept as it is."""
    return mapping.get(v, v) if isinstance(v, str) else v


def _old_key(k):
    """"film:603" → "movie:603", "serie:1" → "series:1", "sasong:7:2" → "season:7:2"."""
    if isinstance(k, str):
        for old, new in _OLD_KEY_PREFIXES:
            if k.startswith(old):
                return new + k[len(old):]
    return k


def _rename(d: dict, names: dict) -> dict:
    return {names.get(k, k): v for k, v in d.items()}


def _list_of_dicts(v, fn) -> list:
    return [fn(e) if isinstance(e, dict) else e for e in v] if isinstance(v, list) else v


def _migrate_for_you_prefs(v):
    if not isinstance(v, dict):
        return v
    out = _rename(v, {"gillar": "liked", "undvik": "avoided", "fran_ar": "from_year", "typ": "type",
                      "utvalt_takt": "featured_cadence"})
    for k in ("liked", "avoided"):
        if isinstance(out.get(k), list):
            out[k] = [_value(_OLD_GENRES, g) for g in out[k]]
    if "type" in out:
        out["type"] = _value(_OLD_FOR_YOU_TYPES, out["type"])
    if "featured_cadence" in out:
        out["featured_cadence"] = _value(_OLD_CADENCES, out["featured_cadence"])
    return out


def _migrate_request_defaults(v):
    if not isinstance(v, dict):
        return v
    out = {}
    for old_type, saved in v.items():
        if isinstance(saved, dict):
            saved = _rename(saved, {"profil": "profile", "rotmapp": "root_folder", "sasonger": "seasons"})
            if "seasons" in saved:
                saved["seasons"] = _value(_OLD_SEASON_CHOICES, saved["seasons"])
        out[_value(_OLD_TYPES, old_type)] = saved
    return out


def _migrate_requested(e: dict) -> dict:
    out = _rename(e, {"typ": "type"})
    if "type" in out:
        out["type"] = _value(_OLD_TYPES, out["type"])
    return out


def _migrate_push(v):
    if not isinstance(v, dict):
        return v
    out = _rename(v, {"hemlig": "secret", "enheter": "devices"})
    if isinstance(out.get("vapid"), dict):
        # The same key pair, only renamed; otherwise the devices' subscriptions stop working.
        out["vapid"] = _rename(out["vapid"], {"privat": "private", "publik": "public"})
    return out


def _migrate_not_interested(e: dict) -> dict:
    out = _rename(e, {"nyckel": "key", "genrer": "genres"})
    if "key" in out:
        out["key"] = _old_key(out["key"])
    return out


def _migrate_signal(e: dict) -> dict:
    out = _rename(e, {"nyckel": "key", "typ": "type", "titel": "title", "handling": "action",
                      "genrer": "genres", "tid": "time"})
    if "key" in out:
        out["key"] = _old_key(out["key"])
    if "type" in out:
        out["type"] = _value(_OLD_TYPES, out["type"])
    if "action" in out:
        out["action"] = _value(_OLD_ACTIONS, out["action"])
    return out


def migrate_mobile_preferences(old: dict) -> dict:
    """The old preferences["mobil"] translated to the shape of preferences["mobile"].

    Keys that are not known are kept unchanged, so nothing is lost by mistake.
    """
    old = copy.deepcopy(old) if isinstance(old, dict) else {}
    out: dict = {}
    for k, v in old.items():
        if k in _DROPPED_KEYS:
            continue
        if k == "tema":
            out["theme"] = _value(_OLD_THEMES, v)
        elif k == "kallor":
            out["sources"] = [_value(_OLD_SOURCES, s) for s in v] if isinstance(v, list) else v
        elif k == "fordig_val":
            out["for_you_prefs"] = _migrate_for_you_prefs(v)
        elif k == "hog_styrning":
            out["stack_controls"] = _value(_OLD_STACK_CONTROLS, v)
        elif k == "trailer_ljud":
            out["trailer_sound"] = v
        elif k == "hog_autostart":
            out["stack_autoplay"] = v
        elif k == "betyg_hoppa":
            out["rating_skipped"] = [_old_key(n) for n in v] if isinstance(v, list) else v
        elif k == "hem_forra":
            out["home_previous_visit"] = v
        elif k == "hem_senast":
            out["home_last_visit"] = v
        elif k == "begaran":
            out["request_defaults"] = _migrate_request_defaults(v)
        elif k == "begart":
            out["requested"] = _list_of_dicts(v, _migrate_requested)
        elif k == "push":
            out["push"] = _migrate_push(v)
        elif k == "ej_intresserad":
            out["not_interested"] = _list_of_dicts(v, _migrate_not_interested)
        elif k == "fordig_signaler":
            out["for_you_signals"] = _list_of_dicts(v, _migrate_signal)
        elif k == "fordig_visade":
            out["for_you_shown"] = [_old_key(n) for n in v] if isinstance(v, list) else v
        else:
            out[k] = v
    return out


def moved_preferences(prefs: dict) -> dict | None:
    """A new preferences dict with "mobil" moved to "mobile", or None when there is nothing to move.

    If "mobile" already exists next to "mobil" (for example because another part of the app
    wrote under the new name before the move was saved), what is under "mobile" wins and the
    old values only fill in what is missing, so that the push secret and the devices survive.
    """
    if "mobil" not in prefs:
        return None
    moved = migrate_mobile_preferences(prefs.get("mobil"))
    current = prefs.get("mobile")
    if isinstance(current, dict):
        moved.update(current)
    out = {k: v for k, v in prefs.items() if k != "mobil"}
    out["mobile"] = moved
    return out


# ── Settings ─────────────────────────────────────────────────────────────────

async def _settings(db: AsyncSession, user_id: int) -> UserSettings | None:
    return (await db.execute(
        select(UserSettings).where(UserSettings.user_id == user_id)
    )).scalar_one_or_none()


def _read_mobile(settings: UserSettings | None) -> dict:
    """preferences["mobile"] to read from; empty if it does not exist.

    Old settings under preferences["mobil"] are seen already moved, but nothing is saved here."""
    prefs = ((settings.preferences or {}) if settings else {})
    moved = moved_preferences(prefs)
    return ((moved if moved is not None else prefs).get("mobile")) or {}


def _write_mobile(settings: UserSettings) -> dict:
    """A copy of preferences["mobile"] of our own that already sits on the row, so
    whatever is changed in it is saved at the next commit. Moves old settings under
    preferences["mobil"] at the same time."""
    prefs = dict(settings.preferences or {})
    moved = moved_preferences(prefs)
    if moved is not None:
        prefs = moved
    mobile = dict(prefs.get("mobile") or {})
    prefs["mobile"] = mobile
    settings.preferences = prefs
    flag_modified(settings, "preferences")
    return mobile


def _skipped(settings: UserSettings | None) -> list[str]:
    return list(_read_mobile(settings).get("rating_skipped") or [])


def _save_skipped(settings: UserSettings, items: list[str]) -> None:
    _write_mobile(settings)["rating_skipped"] = items[-MAX_SKIPPED:]


async def _shows(db: AsyncSession, show_ids: list[int]) -> dict[int, Show]:
    if not show_ids:
        return {}
    return {s.id: s for s in (await db.execute(select(Show).where(Show.id.in_(show_ids)))).scalars().all()}


# ── Just Watched ─────────────────────────────────────────────────────────────

async def _just_watched(db: AsyncSession, user_id: int, skipped: set[str], lang: str | None) -> list[dict]:
    since = utcnow() - timedelta(days=JUST_WATCHED_DAYS)
    items = await _just_watched_movies(db, user_id, since, lang) + await _just_watched_seasons(db, user_id, since, lang)
    return sort_queue(items, skipped)


async def _just_watched_movies(db: AsyncSession, user_id: int, since: datetime, lang: str | None) -> list[dict]:
    rows = (await db.execute(
        select(Media, func.max(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= since,
            Media.media_type == MediaType.movie,
        )
        .group_by(Media.id)
    )).all()
    if not rows:
        return []
    ids = [m.id for m, _ in rows]
    rated = set((await db.execute(
        select(Rating.media_id).where(
            Rating.user_id == user_id,
            Rating.media_id.in_(ids),
            Rating.season_number.is_(None),
        )
    )).scalars().all())
    translated = await get_media_translations(db, ids, lang) if lang else {}
    items = []
    for m, watched_at in rows:
        if m.id in rated:
            continue
        t = translated.get(m.id) or {}
        items.append({
            "key": movie_key(m.id),
            "type": "movie",
            "title": t.get("title") or m.title,
            "year": _year(m.release_date),
            "season": None,
            "episode_count": None,
            "poster": t.get("poster_path") or m.poster_path,
            "backdrop": m.backdrop_path,
            "watched_at": watched_at.isoformat(),
            "rating_target": {"media_type": "movie", "media_id": m.id, "tmdb_id": m.tmdb_id},
        })
    return items


async def _just_watched_seasons(db: AsyncSession, user_id: int, since: datetime, lang: str | None) -> list[dict]:
    # Candidates: (series, season) where some episode was finished within the window.
    candidates = (await db.execute(
        select(Media.show_id, Media.season_number, func.max(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= since,
            Media.media_type == MediaType.episode,
            Media.show_id.isnot(None),
            Media.season_number > 0,
        )
        .group_by(Media.show_id, Media.season_number)
    )).all()
    if not candidates:
        return []
    show_ids = list({k[0] for k in candidates})
    shows = await _shows(db, show_ids)

    watched: dict[tuple[int, int], set[int]] = {}
    for show_id, sn, en in (await db.execute(
        select(Media.show_id, Media.season_number, Media.episode_number)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            Media.show_id.in_(show_ids),
            Media.media_type == MediaType.episode,
        )
        .distinct()
    )).all():
        if en is not None:
            watched.setdefault((show_id, sn), set()).add(en)

    rated = await _rated_seasons(db, user_id, list(shows.values()))
    translated = await get_show_translations(db, show_ids, lang) if lang else {}
    items = []
    for show_id, sn, watched_at in candidates:
        show = shows.get(show_id)
        if not show:
            continue
        count = season_fully_aired(show, sn)
        if not season_complete(watched.get((show_id, sn), set()), count):
            continue
        id_key = ("tmdb", show.tmdb_id, sn) if show.tmdb_id else ("tvdb", show.tvdb_id, sn)
        if id_key in rated:
            continue
        sd = _season_data(show, sn)
        t = translated.get(show_id) or {}
        items.append({
            "key": season_key(show_id, sn),
            "type": "season",
            "title": t.get("title") or show.title,
            "year": _year(sd.get("air_date")) or _year(show.first_air_date),
            "season": sn,
            "episode_count": count,
            "poster": sd.get("poster_path") or t.get("poster_path") or show.poster_path,
            "backdrop": show.backdrop_path,
            "watched_at": watched_at.isoformat(),
            "rating_target": {
                "media_type": "series",
                "tmdb_id": show.tmdb_id,
                "tvdb_id": None if show.tmdb_id else show.tvdb_id,
                "season_number": sn,
            },
        })
    return items


async def _rated_seasons(db: AsyncSession, user_id: int, shows: list[Show]) -> set[tuple[str, int, int]]:
    """("tmdb"|"tvdb", id, season) for seasons I have already rated."""
    # Season ratings sit on the series' Media row (media_type series).
    tmdb_ids = [s.tmdb_id for s in shows if s.tmdb_id]
    tvdb_ids = [s.tvdb_id for s in shows if s.tvdb_id and not s.tmdb_id]
    conditions = []
    if tmdb_ids:
        conditions.append(Media.tmdb_id.in_(tmdb_ids))
    if tvdb_ids:
        conditions.append(Media.tvdb_id.in_(tvdb_ids))
    if not conditions:
        return set()
    rated: set[tuple[str, int, int]] = set()
    for tmdb_id, tvdb_id, sn in (await db.execute(
        select(Media.tmdb_id, Media.tvdb_id, Rating.season_number)
        .join(Rating, Rating.media_id == Media.id)
        .where(
            Rating.user_id == user_id,
            Media.media_type == MediaType.series,
            Rating.season_number.isnot(None),
            Rating.episode_order.is_(None),
            or_(*conditions),
        )
    )).all():
        if tmdb_id:
            rated.add(("tmdb", tmdb_id, sn))
        if tvdb_id:
            rated.add(("tvdb", tvdb_id, sn))
    return rated


# ── Continue ─────────────────────────────────────────────────────────────────

async def _continue_series(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    # Upstream's Next Up, called directly so that hidden/released/unaired is handled there.
    from routers.history import get_next_up

    data = await get_next_up(db=db, current_user=user, limit=None, include_hidden=False)
    items = active(data.get("next_up", []), now)
    shows = await _shows(db, list({p["show_id"] for p in items if p.get("show_id")}))
    out = []
    for p in items:
        show = shows.get(p.get("show_id"))
        sd = _season_data(show, p.get("season_number")) if show else {}
        out.append({
            "type": "series",
            "show_id": p.get("show_id"),
            "show_tmdb_id": p.get("show_tmdb_id"),
            "tmdb_id": p.get("show_tmdb_id"),
            "title": p.get("show_title") or p.get("title"),
            "episode_title": p.get("title"),
            "season": p.get("season_number"),
            "episode": p.get("episode_number"),
            "season_episode_count": sd.get("episode_count"),
            "episodes_left": p.get("episodes_left"),
            "poster": p.get("show_poster_path"),
            "image": p.get("poster_path") or p.get("show_backdrop_path"),
            "backdrop": (show.backdrop_path if show else None) or p.get("show_backdrop_path"),
            "air_date": p.get("release_date"),
            "last_watched_at": parse_time(p.get("last_watched_at")),
        })
    return out


def _read_config(*candidates, url: str, token: str):
    """(url, token) from the first settings object that has both, otherwise None.
    Unlike upstream's _effective_*, root folder and quality are not required,
    since Home only reads."""
    for k in candidates:
        if k is not None and getattr(k, url, None) and getattr(k, token, None):
            return getattr(k, url), getattr(k, token)
    return None


async def _continue_movies(db: AsyncSession, user: User, now: datetime, lang: str | None) -> list[dict]:
    """Started movies: Jellyfin's Continue Watching, plus Scrob's own positions
    (from webhooks) for movies Jellyfin does not know about."""
    movies: dict[int, dict] = {}
    conn = (await db.execute(
        select(MediaServerConnection)
        .where(MediaServerConnection.user_id == user.id, MediaServerConnection.type == "jellyfin")
        .limit(1)
    )).scalar_one_or_none()
    if conn and conn.url and conn.token and conn.server_user_id:
        for f in movies_in_progress(await mobile_sources.jellyfin_in_progress(conn.url, conn.token, conn.server_user_id) or [], now):
            movies[f["tmdb_id"]] = f

    for p, m in (await db.execute(
        select(PlaybackProgress, Media).join(Media, Media.id == PlaybackProgress.media_id)
        .where(
            PlaybackProgress.user_id == user.id,
            Media.media_type == MediaType.movie,
            PlaybackProgress.updated_at >= now - timedelta(days=ACTIVE_DAYS),
        )
    )).all():
        if m.tmdb_id and m.tmdb_id not in movies:
            left = round((m.runtime or 0) * (1 - (p.progress_percent or 0)))
            movies[m.tmdb_id] = {"tmdb_id": m.tmdb_id, "title": m.title, "progress": p.progress_percent or 0,
                                 "minutes_left": left or None, "last_watched_at": p.updated_at}
    if not movies:
        return []

    media = {m.tmdb_id: m for m in (await db.execute(
        select(Media).where(Media.media_type == MediaType.movie, Media.tmdb_id.in_(list(movies)))
    )).scalars().all()}
    translated = await get_media_translations(db, [m.id for m in media.values()], lang) if lang and media else {}
    out = []
    for tmdb, f in movies.items():
        m = media.get(tmdb)
        t = (translated.get(m.id) or {}) if m else {}
        out.append({
            "type": "movie", "tmdb_id": tmdb,
            "title": t.get("title") or (m.title if m else f["title"]),
            "poster": t.get("poster_path") or (m.poster_path if m else None),
            "backdrop": m.backdrop_path if m else None,
            "progress": round(f["progress"], 3), "minutes_left": f["minutes_left"],
            "last_watched_at": f["last_watched_at"],
        })
    return out


async def _continue(db: AsyncSession, user: User, now: datetime, lang: str | None) -> list[dict]:
    rows = await _continue_series(db, user, now) + await _continue_movies(db, user, now, lang)
    rows.sort(key=lambda r: r.get("last_watched_at") or datetime.min, reverse=True)
    for r in rows:
        r["last_watched_at"] = r["last_watched_at"].isoformat() if r.get("last_watched_at") else None
    return rows


# ── New Since Last Visit ─────────────────────────────────────────────────────

async def _watched_episodes(db: AsyncSession, uid: int, tmdbs: set[int], tvdbs: set[int]) -> set[tuple]:
    if not tmdbs and not tvdbs:
        return set()
    rows = (await db.execute(
        select(Show.tmdb_id, Show.tvdb_id, Media.season_number, Media.episode_number)
        .select_from(WatchEvent)
        .join(Media, Media.id == WatchEvent.media_id)
        .join(Show, Show.id == Media.show_id)
        .where(
            WatchEvent.user_id == uid,
            WatchEvent.completed == True,  # noqa: E712
            or_(Show.tmdb_id.in_(tmdbs or {0}), Show.tvdb_id.in_(tvdbs or {0})),
        )
        .distinct()
    )).all()
    watched: set[tuple] = set()
    for tmdb, tvdb, s, a in rows:
        if tmdb:
            watched.add(("tmdb", tmdb, s, a))
        if tvdb:
            watched.add(("tvdb", tvdb, s, a))
    return watched


async def _watched_movies(db: AsyncSession, uid: int, tmdbs: set[int]) -> set[int]:
    if not tmdbs:
        return set()
    return set((await db.execute(
        select(Media.tmdb_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
            Media.media_type == MediaType.movie, Media.tmdb_id.in_(tmdbs),
        )
    )).scalars().all())


async def _new_from_jellyfin(
    db: AsyncSession, uid: int, start: datetime, compare: datetime | None, series: bool, movies: bool,
    lang: str = "sv",
) -> list[dict]:
    """Fallback without Sonarr/Radarr: new episodes in Jellyfin of series I have watched,
    and movies from the watchlist that have arrived in Jellyfin."""
    rows = (await db.execute(
        select(Media, Show, func.max(Collection.added_at))
        .join(Collection, Collection.media_id == Media.id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(Collection.user_id == uid, Collection.added_at >= start)
        .group_by(Media.id, Show.id)
    )).all()
    if not rows:
        return []
    ids = [m.id for m, _, _ in rows]
    watched = set((await db.execute(
        select(WatchEvent.media_id).where(
            WatchEvent.user_id == uid, WatchEvent.completed == True, WatchEvent.media_id.in_(ids),  # noqa: E712
        )
    )).scalars().all())
    show_ids = {s.id for _, s, _ in rows if s is not None}
    followed = set((await db.execute(
        select(Media.show_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, Media.show_id.in_(show_ids or {0}))
        .distinct()
    )).scalars().all())
    wl = await get_watchlist(db, uid)
    in_watchlist = set()
    if wl is not None:
        in_watchlist = set((await db.execute(
            select(ListItem.media_id).where(ListItem.list_id == wl.id)
        )).scalars().all())

    per_series: dict[int, dict] = {}
    out: list[dict] = []
    for m, show, added_at in sorted(rows, key=lambda r: (r[0].season_number or 0, r[0].episode_number or 0)):
        if m.id in watched:
            continue
        if m.media_type == MediaType.episode and series and show is not None and show.id in followed:
            k = per_series.get(show.id)
            if k is None:
                k = per_series[show.id] = {
                    "type": "series", "tmdb_id": show.tmdb_id, "tvdb_id": show.tvdb_id, "title": show.title,
                    "poster": show.poster_path, "season": m.season_number, "episode": m.episode_number,
                    "count": 0, "time": None, "is_new": False, "status": "jellyfin",
                }
                out.append(k)
            k["count"] += 1
            k["time"] = max(filter(None, (k["time"], added_at)))
            k["is_new"] = k["is_new"] or _is_new(added_at, compare)
        elif m.media_type == MediaType.movie and movies and m.id in in_watchlist and m.tmdb_id:
            out.append({
                "type": "movie", "tmdb_id": m.tmdb_id, "tvdb_id": None, "title": m.title, "poster": m.poster_path,
                "time": added_at, "is_new": _is_new(added_at, compare), "status": "jellyfin",
                "text": _movie_text(_year(m.release_date), lang),
            })
    for k in per_series.values():
        k["text"] = _episode_text(k, lang)
    return out


async def _nothing():
    return None


async def _new(db: AsyncSession, user: User, settings: UserSettings | None, now: datetime, compare: datetime | None) -> tuple[list[dict], dict]:
    from routers.media import _get_global_settings
    ui = language_of(_read_mobile(settings))  # the app's language, for the cards' text

    gs = await _get_global_settings(db)
    sonarr = _read_config(settings, gs, url="sonarr_url", token="sonarr_token")
    radarr = _read_config(settings, gs, url="radarr_url", token="radarr_token")
    start = now - timedelta(days=NEW_DAYS)
    cards: list[dict] = []
    services = {"sonarr": False, "radarr": False}

    s_resp, r_resp = await asyncio.gather(
        asyncio.gather(mobile_sources.sonarr_released(*sonarr, start, now), mobile_sources.queue(*sonarr, "episodeId")) if sonarr else _nothing(),
        asyncio.gather(mobile_sources.radarr_released(*radarr, start, now), mobile_sources.queue(*radarr, "movieId")) if radarr else _nothing(),
    )
    if s_resp and s_resp[0] is not None:
        episodes, downloading = s_resp
        tmdbs = {(e.get("series") or {}).get("tmdbId") for e in episodes} - {None, 0}
        tvdbs = {(e.get("series") or {}).get("tvdbId") for e in episodes} - {None, 0}
        cards += new_from_sonarr(episodes, downloading, await _watched_episodes(db, user.id, tmdbs, tvdbs), compare, ui)
        services["sonarr"] = True
    if r_resp and r_resp[0] is not None:
        movies, downloading = r_resp
        tmdbs = {f.get("tmdbId") for f in movies} - {None, 0}
        cards += new_from_radarr(movies, downloading, await _watched_movies(db, user.id, tmdbs), compare, start, now, ui)
        services["radarr"] = True
    if not (services["sonarr"] and services["radarr"]):
        cards += await _new_from_jellyfin(db, user.id, start, compare, series=not services["sonarr"], movies=not services["radarr"], lang=ui)

    # Scrob's own posters (and Swedish titles for movies) first.
    series_tmdb = {k["tmdb_id"] for k in cards if k["type"] == "series" and k["tmdb_id"]}
    movie_tmdb = {k["tmdb_id"] for k in cards if k["type"] == "movie"}
    shows = {s.tmdb_id: s for s in (await db.execute(select(Show).where(Show.tmdb_id.in_(series_tmdb or {0})))).scalars().all()}
    movies_db = {m.tmdb_id: m for m in (await db.execute(
        select(Media).where(Media.media_type == MediaType.movie, Media.tmdb_id.in_(movie_tmdb or {0}))
    )).scalars().all()}
    for k in cards:
        row = shows.get(k["tmdb_id"]) if k["type"] == "series" else movies_db.get(k["tmdb_id"])
        if row is not None and row.poster_path:
            k["poster"] = row.poster_path
    return order_new(cards), services


# ── Ready to Watch ───────────────────────────────────────────────────────────

async def _ready(db: AsyncSession, uid: int, lang: str | None, compare: datetime | None) -> list[dict]:
    """What is in the watchlist and available in Jellyfin, most recently arrived first."""
    wl = await get_watchlist(db, uid)
    if wl is None:
        return []
    rows = (await db.execute(
        select(ListItem).options(selectinload(ListItem.media))
        .where(ListItem.list_id == wl.id, ListItem.season_number.is_(None))
    )).scalars().all()
    movies = {r.media.id: r for r in rows if r.media.media_type == MediaType.movie}
    series = {r.media.tmdb_id: r for r in rows if r.media.media_type != MediaType.movie and r.media.tmdb_id}
    arrived: dict[int, datetime] = {}  # list_item_id → when it arrived in Jellyfin
    if movies:
        for mid, t in (await db.execute(
            select(Collection.media_id, func.max(Collection.added_at))
            .where(Collection.user_id == uid, Collection.media_id.in_(list(movies)))
            .group_by(Collection.media_id)
        )).all():
            arrived[movies[mid].id] = t
        for mid in (await db.execute(
            select(WatchEvent.media_id).where(
                WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
                WatchEvent.media_id.in_(list(movies)),
            )
        )).scalars().all():
            arrived.pop(movies[mid].id, None)
    if series:
        for tmdb, t in (await db.execute(
            select(Show.tmdb_id, func.max(Collection.added_at))
            .select_from(Collection)
            .join(Media, Media.id == Collection.media_id)
            .join(Show, Show.id == Media.show_id)
            .where(Collection.user_id == uid, Show.tmdb_id.in_(list(series)))
            .group_by(Show.tmdb_id)
        )).all():
            arrived[series[tmdb].id] = t
    chosen = sorted((r for r in rows if r.id in arrived), key=lambda r: arrived[r.id] or datetime.min, reverse=True)
    translated = await get_media_translations(db, [r.media_id for r in chosen], lang) if lang and chosen else {}
    out = []
    for r in chosen[:MAX_READY]:
        m = r.media
        t = translated.get(m.id) or {}
        out.append({
            "list_item_id": r.id, "media_id": m.id,
            "type": "movie" if m.media_type == MediaType.movie else "series",
            "tmdb_id": m.tmdb_id, "tvdb_id": m.tvdb_id,
            "title": t.get("title") or m.title, "year": _year(m.release_date),
            "poster": t.get("poster_path") or m.poster_path,
            "is_new": _is_new(arrived[r.id], compare),
        })
    return out


# ── Coming Soon ──────────────────────────────────────────────────────────────

async def _upcoming(db: AsyncSession, user: User, today: date) -> list[dict]:
    from routers.calendar import get_calendar
    try:
        resp = await get_calendar(cached_only=True, sonarr_only=False, sonarr_monitored=False, days=UPCOMING_DAYS + 1, db=db, current_user=user)
    except Exception:
        return []
    end = (today + timedelta(days=UPCOMING_DAYS)).isoformat()
    items = [e for e in (resp.get("calendar") or {}).get("entries", []) if (e.get("air_date") or "9") <= end]
    return upcoming(items, today)


# ── Endpoints ────────────────────────────────────────────────────────────────

def _dedupe(continue_: list[dict], new: list[dict], ready: list[dict]) -> tuple[list[dict], list[dict]]:
    """The same title should only show up once. A series in Continue takes over its
    New card (the row gets its dot and status); whatever is in Continue or New is
    removed from Ready to Watch."""
    new_series = {n["tmdb_id"]: n for n in new if n["type"] == "series" and n["tmdb_id"]}
    for f in continue_:
        n = new_series.get(f["tmdb_id"]) if f["type"] == "series" else None
        if n is not None:
            f["is_new"] = n["is_new"]
            f["status"] = n["status"]
            f["download_percent"] = n.get("percent")
    in_continue = {(f["type"], f["tmdb_id"]) for f in continue_}
    new = [n for n in new if (n["type"], n["tmdb_id"]) not in in_continue]
    taken = in_continue | {(n["type"], n["tmdb_id"]) for n in new}
    ready = [r for r in ready if (r["type"], r["tmdb_id"]) not in taken]
    return new, ready


@router.get("/home")
async def home(
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.mobile_watchlist import schedule_cleanup
    schedule_cleanup(background, current_user.id)
    # Explore and its trailers are built in the background, so they are ready when I go there.
    from routers.mobile_explore import prewarm
    prewarm(current_user.id)
    now = utcnow()
    today = datetime.now(ZoneInfo("Europe/Stockholm")).date()
    settings = await _settings(db, current_user.id)
    lang = await get_user_metadata_language(db, current_user.id)
    compare, to_save = last_visit(_read_mobile(settings), now)

    just_watched = await _just_watched(db, current_user.id, set(_skipped(settings)), lang)
    continue_ = await _continue(db, current_user, now, lang)
    new, services = await _new(db, current_user, settings, now, compare)
    ready = await _ready(db, current_user.id, lang, compare)
    coming = await _upcoming(db, current_user, today)
    new, ready = _dedupe(continue_, new, ready)
    order = smart_order({
        "new": sum(1 for k in new if k["is_new"]),
        "continue": sum(1 for k in continue_ if k.get("is_new")),
        "ready": sum(1 for k in ready if k["is_new"]),
    })

    if settings is not None:
        _write_mobile(settings).update(to_save)
        await db.commit()

    return {
        "just_watched": just_watched, "new": new, "continue": continue_, "ready": ready, "upcoming": coming,
        "order": order, "last_visit": compare.isoformat() if compare else None, "services": services,
    }


class SkipIn(BaseModel):
    key: str = Field(..., max_length=64, pattern=r"^(movie:\d+|season:\d+:\d+)$")


@router.post("/rating-queue/skip")
async def skip(
    body: SkipIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Skip a title in the rating queue. Can be undone with DELETE."""
    settings = await _settings(db, current_user.id)
    if settings is None:
        settings = UserSettings(user_id=current_user.id)
        db.add(settings)
    items = _skipped(settings)
    if body.key not in items:
        items.append(body.key)
        _save_skipped(settings, items)
        await db.commit()
    return {"status": "ok"}


@router.delete("/rating-queue/skip")
async def undo_skip(
    key: str = Query(..., max_length=64),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    if settings is not None:
        items = _skipped(settings)
        if key in items:
            items.remove(key)
            _save_skipped(settings, items)
            await db.commit()
    return {"status": "ok"}


# ── Settings for the mobile app (S2) ─────────────────────────────────────────

THEMES = ("cinema", "streaming", "scrob")
SOURCES = ("imdb", "rt", "audience")
STACK_CONTROLS = ("both", "swipe", "buttons")


class SettingsIn(BaseModel):
    theme: str | None = Field(None, pattern=r"^(cinema|streaming|scrob)$")
    # Rating sources that are shown (IMDb, critics, audience). Empty list = none.
    sources: list[str] | None = None
    # For You and Featured (mobile_for_you.clean_prefs): genres, year, type and how often the lists change.
    for_you: dict | None = None
    # How the stack is controlled: swipe and buttons, swipe only or buttons only.
    stack_controls: str | None = Field(None, pattern=r"^(both|swipe|buttons)$")
    # Trailers: sound on from the start (the choice then carries over between cards) and autoplay in the stack.
    trailer_sound: bool | None = None
    stack_autoplay: bool | None = None
    # The app's language (core/mobile_i18n).
    language: str | None = Field(None, pattern=r"^(sv|en)$")


def clean_sources(v) -> list[str]:
    """Only known sources, in a fixed order. If the choice is missing, all are shown."""
    if not isinstance(v, list):
        return list(SOURCES)
    return [k for k in SOURCES if k in v]


def stack_controls_for(mobile: dict) -> str:
    s = mobile.get("stack_controls")
    return s if s in STACK_CONTROLS else "both"


def _settings_out(mobile: dict) -> dict:
    from routers.mobile_for_you import GENRE_CHOICES, clean_prefs, genre_choice_name
    theme = mobile.get("theme")
    lang = language_of(mobile)
    return {
        "theme": theme if theme in THEMES else "cinema",
        "sources": clean_sources(mobile.get("sources")),
        "for_you": clean_prefs(mobile.get("for_you_prefs")),
        "stack_controls": stack_controls_for(mobile),
        "trailer_sound": bool(mobile.get("trailer_sound")),
        "stack_autoplay": bool(mobile.get("stack_autoplay")),
        "language": language_of(mobile),
        "genres": [{"id": g, "name": genre_choice_name(g, lang)} for g in GENRE_CHOICES],
    }


@router.get("/settings")
async def get_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    return _settings_out(_read_mobile(settings))


@router.post("/settings")
async def save_settings(
    body: SettingsIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    if settings is None:
        # Without a settings row the language is unknown; the one being saved is used if there is one.
        raise HTTPException(status_code=404, detail=pick(body.language or "sv", "Inställningar saknas", "Settings not found"))
    mobile = _write_mobile(settings)
    if body.theme is not None:
        mobile["theme"] = body.theme
    if body.sources is not None:
        mobile["sources"] = clean_sources(body.sources)
    if body.for_you is not None:
        from routers.mobile_for_you import clean_prefs
        mobile["for_you_prefs"] = clean_prefs({**clean_prefs(mobile.get("for_you_prefs")), **body.for_you})
    if body.stack_controls is not None:
        mobile["stack_controls"] = body.stack_controls
    if body.trailer_sound is not None:
        mobile["trailer_sound"] = body.trailer_sound
    if body.stack_autoplay is not None:
        mobile["stack_autoplay"] = body.stack_autoplay
    if body.language is not None:
        mobile["language"] = body.language
    await db.commit()
    return _settings_out(mobile)
