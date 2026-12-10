"""Scrob Mobile – Explore, search and the title page (phase 2). Fork-owned file (branch mobil).

Each view gets one combined, slim response:

- GET /mobile/explore: featured (U1), for you with a reason based on my ratings
  (U2) and popular right now for movies and series (U3). Every card has a status
  (U5) and IMDb/RT from the cache (U4).
- GET /mobile/search?q=: titles and people (U6).
- GET /mobile/person/{id}: the person's titles, for hits on people.
- GET /mobile/title/{movie|series}/{tmdb_id}: the title page (T1, T2, T4, T5).
- POST/DELETE /mobile/watchlist: add to or remove from the watchlist by type and TMDB id.

Requests (Radarr/Sonarr) and push come in a later step. The lists from TMDB are
cached for a while per user; status, watchlist and ratings are always recomputed.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core import external_ratings, mobile_sources, tmdb
from core.mobile_i18n import MONTHS_EN, both, is_bilingual, language_of, localize, pick, user_language
from core.native_watchlist import get_or_create_watchlist, get_watchlist
from core.translations import get_user_metadata_language
from db import AsyncSessionLocal, get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.events import WatchEvent
from models.external_rating import ExternalRating
from models.lists import ListItem
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
from routers import mobile_for_you, mobile_trailer_files

logger = logging.getLogger(__name__)
router = APIRouter()

CACHE_SEC = 15 * 60
MAX_SEEDS = 6            # at most this many of my ratings are used as seeds for For You
MAX_FOR_YOU = 15         # the week's For You stack (what already exists or is watched is removed when shown)
MAX_FEATURED = 5
MAX_POPULAR = 20
MAX_RATING_FETCHES = 12  # MDBList calls in the background per load (quota: 1000/day)
MIN_VOTES = 100          # suggestions with fewer TMDB votes are too obscure to trust
MIN_AVERAGE = 6.5
# News, reality and talk shows: never suggestions and not the person's "titles".
EXCLUDED_GENRES = {10763, 10764, 10767}
MIN_PERSON_POPULARITY = 3.0  # unknown names that just happen to match are not shown

_cache: dict[tuple[int, str], tuple[float, dict]] = {}


# ── Pure logic (tested in tests/test_mobile_explore.py) ──────────────────────

def year_of(date_str: str | None) -> int | None:
    return int(date_str[:4]) if date_str and date_str[:4].isdigit() else None


def rating_text(rating: float, lang: str = "sv") -> str:
    """9.0 -> "9", 7.5 -> "7,5" (English: "7.5")."""
    if float(rating).is_integer():
        return str(int(rating))
    return f"{rating:.1f}" if lang == "en" else f"{rating:.1f}".replace(".", ",")


def card_from_tmdb(r: dict, type_: str | None = None) -> dict | None:
    """A card from a TMDB result (trending, recommendations, search/multi)."""
    mt = type_ or {"movie": "movie", "tv": "series"}.get(r.get("media_type") or "")
    if mt not in ("movie", "series") or not r.get("id"):
        return None
    date_str = r.get("release_date") or r.get("first_air_date")
    return {
        "type": mt,
        "tmdb_id": r["id"],
        "title": r.get("title") or r.get("name") or "",
        "year": year_of(date_str),
        "date": date_str,
        "poster": r.get("poster_path"),
        "backdrop": r.get("backdrop_path"),
        "overview": r.get("overview") or "",
        "popularity": r.get("popularity") or 0,
        "genres": [g for g in (r.get("genre_ids") or []) if isinstance(g, int)],
    }


def excluded_genre(r: dict) -> bool:
    """A TMDB result in EXCLUDED_GENRES (news, reality, talk show)."""
    return bool(set(r.get("genre_ids") or []) & EXCLUDED_GENRES)


def good_suggestion(r: dict) -> bool:
    """A TMDB suggestion that is well known and well liked enough to show."""
    if excluded_genre(r):
        return False
    return (r.get("vote_count") or 0) >= MIN_VOTES and (r.get("vote_average") or 0) >= MIN_AVERAGE


def interleave_fairly(per_seed: list[tuple[str, list[dict]]], max_count: int, excluded: set[tuple[str, int]]) -> list[dict]:
    """Take suggestions in turn from each seed, so that no single rating takes over.

    per_seed: [(reason, [card, ...]), ...] in seed order.
    """
    out: list[dict] = []
    seen = set(excluded)

    def next_new(remaining) -> dict | None:
        """The next card in the seed's queue that is not already included or excluded (consumes the queue up to it)."""
        return next((c for c in remaining if (c["type"], c["tmdb_id"]) not in seen), None)

    queues = [(reason, iter(cards)) for reason, cards in per_seed]
    while len(out) < max_count:
        added = False
        for reason, remaining in queues:
            c = next_new(remaining)
            if c is not None:
                seen.add((c["type"], c["tmdb_id"]))
                out.append({**c, "reason": reason})
                added = True
            if len(out) >= max_count:
                break
        if not added:
            break
    return out


def key_for(type_: str, tmdb_id: int) -> str:
    return f"{type_}:{tmdb_id}"


def dislikes(not_interested: list[dict]) -> dict[int, int]:
    """How many titles I have said Not interested to, per genre."""
    counts: dict[int, int] = {}
    for e in not_interested:
        for g in e.get("genres") or []:
            counts[g] = counts.get(g, 0) + 1
    return counts


def sort_out_dislikes(cards: list[dict], counts: dict[int, int], threshold: int = 2) -> list[dict]:
    """U9 "fewer like this": cards in genres I have often dismissed end up last (stable)."""
    def penalty(c: dict) -> int:
        return sum(counts.get(g, 0) for g in c.get("genres") or [] if counts.get(g, 0) >= threshold)
    return sorted(cards, key=penalty)


MONTHS = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"]


def reason_for(c: dict, today: date, lang: str = "sv") -> str:
    """Why a popular card is featured, when it does not come from my ratings."""
    popular = pick(lang, "Populär just nu", "Popular right now")
    try:
        day = date.fromisoformat((c.get("date") or "")[:10])
    except ValueError:
        return popular
    if day > today:
        # The frontend recognises premieres by /^Premi(är|ere)/.
        if lang == "en":
            return f"Premieres {day.day} {MONTHS_EN[day.month - 1]}"
        return f"Premiär {day.day} {MONTHS[day.month - 1]}"
    if (today - day).days <= 45:
        if lang == "en":
            return "New movie, popular right now" if c["type"] == "movie" else "New series, popular right now"
        return "Ny film, populär just nu" if c["type"] == "movie" else "Ny serie, populär just nu"
    return popular


# Texts on the Explore cards that are built in both languages ({"sv": ..., "en": ...}), saved
# like that and resolved to my language when they are sent (core/mobile_i18n.localize).
TEXT_FIELDS = ("reason", "similar_to", "extent", "genre_names", "facts", "themes")


def seed_reason(name: str, rating: float, season: int | None, lang: str = "sv") -> str:
    """Why a suggestion comes from one of my ratings."""
    if lang == "en":
        return f"Because you gave {f'{name} season {season}' if season else name} {rating_text(rating, 'en')}"
    return f"Eftersom du gav {f'{name} säsong {season}' if season else name} {rating_text(rating)}"


def signal_reason(name: str, action: str, lang: str = "sv") -> str:
    """Why a suggestion comes from something I requested or added to the watchlist in the stack."""
    if action == "request":
        return pick(lang, f"Eftersom du begärde {name}", f"Because you requested {name}")
    return pick(lang, f"Eftersom du lade {name} i Att se", f"Because you added {name} to your watchlist")


def similar_to(name: str, lang: str = "sv") -> str:
    # The frontend removes the prefix to get the title: keep exactly "Liknar " / "Similar to ".
    return pick(lang, f"Liknar {name}", f"Similar to {name}")


def saved_in_one_language(cards: list[dict]) -> bool:
    """Cards saved before the texts were bilingual (only Swedish)."""
    return any(f in c and c[f] is not None and not is_bilingual(c[f]) for c in cards for f in TEXT_FIELDS)


def localize_cards(cards: list[dict], lang: str) -> list[dict]:
    return [localize(c, lang, TEXT_FIELDS) for c in cards]


def status_for(state: dict) -> str | None:
    """U5: "jellyfin", "requested" or None. "downloading" is set by _enrich from the Radarr/Sonarr queue."""
    if (state.get("collection_pct") or 0) > 0 or state.get("in_library_collection"):
        return "jellyfin"
    if state.get("is_monitored"):
        return "requested"
    return None


def external_ratings_out(ratings: dict | None) -> dict | None:
    """IMDb (0–10), RT critics and RT audience (percent) from the MDBList cache."""
    if not ratings:
        return None

    def v(key: str):
        return (ratings.get(key) or {}).get("value")

    out = {"imdb": v("imdb"), "rt": v("tomatometer"), "rt_audience": v("popcornmeter")}
    return out if any(x is not None for x in out.values()) else None


# ── State: status, watchlist, watched, my rating ─────────────────────────────

async def _queue_map(db: AsyncSession, user_id: int) -> tuple[dict, dict]:
    """What is downloading in Radarr and Sonarr right now: (movies, series), TMDB id ->
    (size, left). The queue is kept for a minute (mobile_sources), so this is fast."""
    from routers.media import _get_global_settings
    from routers.mobile_home import _read_config, _settings

    async def records(config) -> list:
        return await mobile_sources.queue_records(*config) if config else []

    try:
        settings, gs = await _settings(db, user_id), await _get_global_settings(db)
        r, s = await asyncio.gather(
            records(_read_config(settings, gs, url="radarr_url", token="radarr_token")),
            records(_read_config(settings, gs, url="sonarr_url", token="sonarr_token")),
        )
        return mobile_sources.queue_by_tmdb(r, "movie"), mobile_sources.queue_by_tmdb(s, "series")
    except Exception:
        return {}, {}


async def _enrich(db: AsyncSession, user_id: int, cards: list[dict], wait_for_ratings: int = 0) -> list[dict]:
    """Adds status, in_watchlist, watched, my_rating and ratings (IMDb/RT) to the cards."""
    if not cards:
        return cards
    from routers.media import enrich_with_state

    tmp = [{"type": c["type"], "tmdb_id": c["tmdb_id"]} for c in cards]
    await enrich_with_state(db, user_id, tmp)
    watchlist = await get_watchlist(db, user_id)
    watchlist_id = watchlist.id if watchlist else None

    # The ratings from the MDBList cache in the database, per (media_type, tmdb_id).
    pairs = [("movie" if c["type"] == "movie" else "show", c["tmdb_id"]) for c in cards]
    ratings = {
        (r.media_type, r.tmdb_id): external_ratings.sanitize(r.ratings)
        for r in (await db.execute(
            select(ExternalRating).where(or_(*[
                and_(ExternalRating.media_type == mt, ExternalRating.tmdb_id == tid) for mt, tid in set(pairs)
            ]))
        )).scalars().all()
    }

    # The first cards (featured) wait for fresh ratings; the rest are fetched in the background.
    api_key = await external_ratings.resolve_api_key(db, user_id)
    if api_key and wait_for_ratings:
        fresh = await asyncio.gather(*[_external_raw(api_key, mt, tid) for mt, tid in pairs[:wait_for_ratings]])
        for p, f in zip(pairs[:wait_for_ratings], fresh):
            if f:
                ratings[p] = f
    if api_key:
        missing = [p for p in pairs[wait_for_ratings:] if p not in ratings][:MAX_RATING_FETCHES]
        if missing:
            asyncio.get_running_loop().create_task(_fetch_ratings_in_background(api_key, missing))

    queue_movies, queue_series = await _queue_map(db, user_id)
    for c, t, p in zip(cards, tmp, pairs):
        c["status"] = status_for(t)
        # Downloading: what is not in Jellyfin but is in the queue, with percent.
        q = (queue_movies if c["type"] == "movie" else queue_series).get(c["tmdb_id"])
        if q and c["status"] != "jellyfin":
            c["status"] = "downloading"
            c["percent"] = mobile_sources.percent(*q)
        c["in_watchlist"] = bool(watchlist_id and watchlist_id in (t.get("in_lists") or []))
        c["watched"] = bool(t.get("watched"))
        c["my_rating"] = t.get("user_rating")
        c["ratings"] = external_ratings_out(ratings.get(p))
        c.pop("popularity", None)
    return cards


async def _fetch_ratings_in_background(api_key: str, pairs: list[tuple[str, int]]) -> None:
    sem = asyncio.Semaphore(3)

    async def one(mt: str, tid: int) -> None:
        async with sem:
            try:
                async with AsyncSessionLocal() as s:
                    await external_ratings.get_ratings(s, api_key, mt, tid)
            except Exception:
                pass

    await asyncio.gather(*[one(mt, tid) for mt, tid in pairs])


# ── Explore ──────────────────────────────────────────────────────────────────

async def _seeds(db: AsyncSession, user_id: int) -> list[tuple[dict, str, int, str]]:
    """My latest high ratings: [(reason in both languages, type, tmdb_id, title)]."""
    rows = (await db.execute(
        select(Rating, Media)
        .join(Media, Media.id == Rating.media_id)
        .where(
            Rating.user_id == user_id,
            Rating.rating >= 8,
            Media.tmdb_id.isnot(None),
            Media.media_type.in_([MediaType.movie, MediaType.series]),
        )
        .order_by(desc(Rating.rating), desc(Rating.rated_at))
        .limit(40)
    )).all()
    out: list[tuple[dict, str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    for r, m in rows:
        type_ = "movie" if m.media_type == MediaType.movie else "series"
        if (type_, m.tmdb_id) in seen:
            continue
        seen.add((type_, m.tmdb_id))
        out.append((both(seed_reason, m.title, r.rating, r.season_number), type_, m.tmdb_id, m.title))
        if len(out) >= MAX_SEEDS:
            break
    return out


async def _watched_tmdb(db: AsyncSession, user_id: int) -> set[tuple[str, int]]:
    """Movies and series I have watched something of or rated – not suggested in For You."""
    movies = (await db.execute(
        select(Media.tmdb_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == user_id, Media.media_type == MediaType.movie, Media.tmdb_id.isnot(None))
        .distinct()
    )).scalars().all()
    series = (await db.execute(
        select(Show.tmdb_id).join(Media, Media.show_id == Show.id)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == user_id, Show.tmdb_id.isnot(None))
        .distinct()
    )).scalars().all()
    rated = (await db.execute(
        select(Media.media_type, Media.tmdb_id).join(Rating, Rating.media_id == Media.id)
        .where(Rating.user_id == user_id, Media.tmdb_id.isnot(None))
    )).all()
    out = {("movie", t) for t in movies} | {("series", t) for t in series}
    out |= {("movie" if mt == MediaType.movie else "series", t) for mt, t in rated if mt in (MediaType.movie, MediaType.series)}
    return out


async def _lists(db: AsyncSession, user_id: int, lang: str | None) -> dict:
    """What comes from TMDB. Cached CACHE_SEC per user. The texts (reason, similar_to) are in
    both languages, so the cache does not depend on the app's language."""
    cache_key = (user_id, lang or "")
    hit = _cache.get(cache_key)
    if hit and time.monotonic() - hit[0] < CACHE_SEC:
        return hit[1]

    from routers.media import _dropped_tmdb_ids, get_user_tmdb_key
    api_key = await get_user_tmdb_key(db, user_id)
    seeds = await _seeds(db, user_id)
    # Phase 3: what I just requested or added to the watchlist from the stack also becomes seeds.
    signals = _mobile_prefs(await _user_settings(db, user_id)).get("for_you_signals") or []
    in_seeds = {(type_, tid) for _, type_, tid, _ in seeds}
    for sg in mobile_for_you.signal_seeds(signals):
        if (sg["type"], sg["tmdb_id"]) in in_seeds:
            continue
        name = sg.get("title") or ""
        reason = both(signal_reason, name, sg["action"])
        seeds.append((reason, sg["type"], sg["tmdb_id"], name))

    async def recs(type_: str, tid: int) -> dict:
        kind = "movie" if type_ == "movie" else "tv"
        return await tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{tid}/recommendations", headers=tmdb.get_headers(api_key),
                               params={"language": lang} if lang else None)

    def tmdb_list(path: str, **extra) -> "asyncio.Future":
        params = {"page": 1, "region": "SE", **extra}
        if lang:
            params["language"] = lang
        return tmdb._get(f"{tmdb.TMDB_BASE}/{path}", headers=tmdb.get_headers(api_key), params=params)

    today = date.today()
    responses = await asyncio.gather(
        tmdb.get_trending_movies("week", api_key=api_key, language=lang),
        tmdb.get_trending_shows("week", api_key=api_key, language=lang),
        tmdb_list("movie/upcoming"),
        # New series: premiered in the last 90 days, no soaps, kids' or talk shows.
        # (New seasons of what I follow already show up in Continue and Coming Soon on Home.)
        tmdb_list(
            "discover/tv",
            sort_by="popularity.desc",
            **{
                "first_air_date.gte": (today - timedelta(days=90)).isoformat(),
                "first_air_date.lte": today.isoformat(),
                "vote_count.gte": 20,
                "without_genres": "10762,10763,10764,10766,10767",
            },
        ),
        *[recs(type_, tid) for _, type_, tid, _ in seeds],
        return_exceptions=True,
    )

    def results(s) -> list[dict]:
        return s.get("results", []) if isinstance(s, dict) else []

    movies = [c for r in results(responses[0]) if (c := card_from_tmdb(r, "movie"))]
    series = [c for r in results(responses[1]) if (c := card_from_tmdb(r, "series"))]
    today_iso = today.isoformat()
    in_cinemas_soon = sorted(
        [c for r in results(responses[2]) if (c := card_from_tmdb(r, "movie")) and (c["date"] or "") > today_iso and c["poster"]],
        key=lambda c: c["date"],
    )
    new_series = [
        c for r in results(responses[3])
        if not excluded_genre(r) and (c := card_from_tmdb(r, "series")) and c["poster"]
    ]
    per_seed = [
        (reason, [{**c, "similar_to": both(similar_to, name)} for r in results(s) if good_suggestion(r) and (c := card_from_tmdb(r, type_))])
        for (reason, type_, _, name), s in zip(seeds, responses[4:])
    ]

    watched = await _watched_tmdb(db, user_id)
    dropped_movies, dropped_series = await _dropped_tmdb_ids(db, user_id)
    excluded = watched | {("movie", t) for t in dropped_movies} | {("series", t) for t in dropped_series}
    for_you = interleave_fairly(per_seed, MAX_FOR_YOU, excluded)

    # Featured: two from For You and the rest from the most popular, all with a backdrop.
    featured = [dict(c) for c in for_you if c.get("backdrop")][:2]
    chosen = {(c["type"], c["tmdb_id"]) for c in featured}
    popular = sorted(
        [c for c in movies[:10] + series[:10] if c.get("backdrop") and (c["type"], c["tmdb_id"]) not in excluded],
        key=lambda c: -c["popularity"],
    )
    for c in popular:
        if len(featured) >= MAX_FEATURED:
            break
        if (c["type"], c["tmdb_id"]) in chosen:
            continue
        featured.append({**c, "reason": both(reason_for, c, today)})
        chosen.add((c["type"], c["tmdb_id"]))

    data = {
        "featured": featured,
        "for_you": for_you,
        "popular_movies": movies[:MAX_POPULAR],
        "popular_series": series[:MAX_POPULAR],
        "in_cinemas_soon": in_cinemas_soon[:MAX_POPULAR],
        "new_series": new_series[:MAX_POPULAR],
        "has_seeds": bool(seeds),
        # For the For You stack, which is filtered by the settings (mobile_for_you.matches).
        "for_you_pool": per_seed,
        "excluded": excluded,
    }
    _cache[cache_key] = (time.monotonic(), data)
    return data


# ── Featured with logo, textless poster and trailer ──────────────────────────

EXTRA_SEC = 24 * 3600
_extra: dict[tuple[str, int, str], tuple[float, dict]] = {}


def _image_language(b: dict) -> str | None:
    """Textless images have no language (null, sometimes "xx")."""
    s = b.get("iso_639_1")
    return None if s == "xx" else s


def best_image(images: list[dict], languages: list[str | None]) -> str | None:
    """The best voted image in the first language in `languages` that has any."""
    for s in languages:
        hits = [b for b in images if _image_language(b) == s and b.get("file_path")]
        if hits:
            return max(hits, key=lambda b: (b.get("vote_average") or 0, b.get("width") or 0))["file_path"]
    return None


MIN_LOGO_ASPECT = 1.5  # width/height: emblems without the title's name are roughly square


def wide_logo(logos: list[dict], languages: list[str | None]) -> str | None:
    """The best logo that is wide enough to be the title's name and not just an emblem."""
    def aspect(b: dict) -> float:
        if b.get("aspect_ratio"):
            return float(b["aspect_ratio"])
        return (b.get("width") or 0) / max(1, b.get("height") or 1)

    wide = [b for b in logos if aspect(b) >= MIN_LOGO_ASPECT]
    # PNG before SVG in the same language: TMDB's PNG copies of SVG logos are sometimes empty,
    # and Safari cannot measure SVGs.
    for s in languages:
        in_language = [b for b in wide if _image_language(b) == s]
        if in_language:
            non_svg = [b for b in in_language if not str(b.get("file_path") or "").lower().endswith(".svg")]
            return best_image(non_svg or in_language, [s])
    return None


async def _featured_extra(api_key: str | None, lang: str | None, cards: list[dict]) -> None:
    """Adds logo, textless poster and trailer to the Featured cards (cached for a day)."""
    code = mobile_for_you.language_code(lang)
    image_languages = mobile_for_you.tmdb_languages(lang)

    async def one(c: dict) -> None:
        cache_key = (c["type"], c["tmdb_id"], lang or "")
        hit = _extra.get(cache_key)
        if not hit or time.monotonic() - hit[0] > EXTRA_SEC:
            kind = "movie" if c["type"] == "movie" else "tv"
            try:
                images, videos = await asyncio.gather(
                    tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{c['tmdb_id']}/images", headers=tmdb.get_headers(api_key),
                              params={"include_image_language": image_languages}),
                    tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{c['tmdb_id']}/videos", headers=tmdb.get_headers(api_key)),
                )
            except Exception:
                return
            images = images or {}
            trailer = mobile_for_you.best_trailer((videos or {}).get("results") or [], lang)
            hit = (time.monotonic(), {
                "logo": wide_logo(images.get("logos") or [], [code, "en", None]),
                "textless_poster": best_image(images.get("posters") or [], [None]),
                "trailer": trailer["key"] if trailer else None,
            })
            _extra[cache_key] = hit
        c.update(hit[1])

    await asyncio.gather(*(one(c) for c in cards))


# ── Settings: user_settings.preferences["mobile"] ────────────────────────────
# Reading and writing go through mobile_home's shared helpers, so that the one-time move of
# the old preferences["mobil"] to preferences["mobile"] applies here too.

async def _user_settings(db: AsyncSession, user_id: int):
    from routers.mobile_home import _settings
    return await _settings(db, user_id)


async def _settings_or_404(db: AsyncSession, user_id: int):
    settings = await _user_settings(db, user_id)
    if settings is None:
        # Without a settings row there is no chosen language, so this is Swedish (the default).
        raise HTTPException(status_code=404, detail="Inställningar saknas")
    return settings


def _mobile_prefs(settings) -> dict:
    """A copy of preferences["mobile"] (empty without settings)."""
    from routers.mobile_home import _read_mobile
    return dict(_read_mobile(settings))


def _save_mobile(settings, mobile: dict) -> None:
    """Writes preferences["mobile"] back. The caller commits."""
    from routers.mobile_home import _write_mobile
    target = _write_mobile(settings)
    target.clear()
    target.update(mobile)


# ── Featured and the For You stack, saved per period ─────────────────────────

STACK_FIELDS = ("type", "tmdb_id", "title", "year", "date", "poster", "backdrop", "genres", "reason", "similar_to")


def _stack_key(prefs: dict, lang: str | None) -> str:
    """The stack is rebuilt when the prefs or the language change."""
    return f"{mobile_for_you.prefs_key(prefs)}|{lang or ''}"


async def _build_stack(db: AsyncSession, user_id: int, mobile: dict, prefs: dict, api_key: str | None, lang: str | None,
                       lists: dict) -> list[dict]:
    """A new stack: suggestions that match the prefs, have not been shown in the stack before and
    do not already exist, are not requested, in the watchlist, watched or dismissed."""
    already = set(mobile.get("for_you_shown") or []) | (lists.get("excluded") or set())
    pool = [(r, [c for c in cs if mobile_for_you.matches(c, prefs)]) for r, cs in lists.get("for_you_pool") or []]
    candidates = [{f: c.get(f) for f in STACK_FIELDS} for c in interleave_fairly(pool, MAX_FOR_YOU * 4, already)]
    enriched = await _enrich(db, user_id, [dict(c) for c in candidates])
    ok = {(c["type"], c["tmdb_id"]) for c in enriched if not mobile_for_you.should_hide(c)}
    # Phase 3: best match against my swipes and chosen genres first, newer titles with a head start.
    stack = mobile_for_you.sort_by_taste(
        [c for c in candidates if (c["type"], c["tmdb_id"]) in ok],
        mobile.get("for_you_signals") or [], prefs, datetime.now(timezone.utc),
    )[:MAX_FOR_YOU]
    if stack:
        await mobile_for_you.enrich_stack(api_key, lang, stack)
    return stack


async def _period_lists(db: AsyncSession, user_id: int, settings, api_key: str | None, lang: str | None,
                        lists: dict) -> tuple[list[dict], list[dict], dict]:
    """Featured is kept fixed for a day or a week (the settings) and the For You stack until it
    has been swiped through. Both are saved in preferences; the stack is rebuilt when the prefs change."""
    mobile = _mobile_prefs(settings)
    prefs = mobile_for_you.clean_prefs(mobile.get("for_you_prefs"))
    changed = False
    # Cards saved before the texts were bilingual are only Swedish: in English they are rebuilt.
    english = language_of(mobile) == "en"

    # Featured
    f_key = f"{mobile_for_you.period_for(prefs['featured_cadence'], date.today())}|{lang or ''}"
    f_saved = mobile.get("featured") or {}
    if f_saved.get("key") == f_key and f_saved.get("cards") and not (english and saved_in_one_language(f_saved["cards"])):
        featured = f_saved["cards"]
    else:
        featured = [{f: v for f, v in c.items() if f != "popularity"} for c in lists["featured"]]
        if featured:
            mobile["featured"] = {"key": f_key, "cards": featured}
            changed = True

    # For You: the stack stays until it has been swiped through (see explore) or the prefs change.
    s_key = _stack_key(prefs, lang)
    s_saved = mobile.get("for_you_stack") or {}
    if s_saved.get("key") == s_key and s_saved.get("cards") and not (english and saved_in_one_language(s_saved["cards"])):
        stack = s_saved["cards"]
    else:
        stack = await _build_stack(db, user_id, mobile, prefs, api_key, lang, lists)
        if stack:
            mobile["for_you_stack"] = {"key": s_key, "cards": stack}
            changed = True

    if changed and settings is not None:
        _save_mobile(settings, mobile)
        await db.commit()
    # Copies, so that what was saved does not change when the cards are enriched.
    return [dict(c) for c in featured], [dict(c) for c in stack], prefs


MAX_SHOWN = 300


def _remember_shown(mobile: dict, cards: list[dict]) -> bool:
    """Remembers titles shown in the stack, so that Reset can remove the choices for them."""
    shown = list(mobile.get("for_you_shown") or [])
    new = [key_for(c["type"], c["tmdb_id"]) for c in cards]
    new = [k for k in new if k not in shown]
    if not new:
        return False
    mobile["for_you_shown"] = (shown + new)[-MAX_SHOWN:]
    return True


def _clear_test_mode(mobile: dict) -> bool:
    """The stack's test mode has been removed: removes what it saved (under its old keys).
    True if something was removed."""
    test = mobile.pop("fordig_test", None)
    test_stack = mobile.pop("fordig_testhog", None)
    return test is not None or test_stack is not None


@router.get("/explore")
async def explore(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    _last_built[current_user.id] = time.monotonic()
    return await _build_explore(db, current_user.id)


async def _build_explore(db: AsyncSession, user_id: int) -> dict:
    """Everything in Explore. Runs on visits, and in the background (prewarm) so that Featured and
    the stack, and their trailers, are ready before I get there."""
    lang = await get_user_metadata_language(db, user_id)
    lists = await _lists(db, user_id, lang)
    settings = await _user_settings(db, user_id)
    not_interested = _not_interested(settings)
    removed = {e["key"] for e in not_interested}
    counts = dislikes(not_interested)

    def clean(cards: list[dict]) -> list[dict]:
        return [dict(c) for c in cards if key_for(c["type"], c["tmdb_id"]) not in removed]

    from routers.media import get_user_tmdb_key
    tmdb_key = await get_user_tmdb_key(db, user_id)
    featured, stack, prefs = await _period_lists(db, user_id, settings, tmdb_key, lang, lists)
    featured = await _enrich(db, user_id, clean(featured), wait_for_ratings=MAX_FEATURED)
    await _featured_extra(tmdb_key, lang, featured)
    # For You is the saved stack. What is already shown at the top is not repeated, and what
    # already exists, is requested, in the watchlist or watched is skipped. When everything has
    # been swiped a new one comes.
    in_featured = {(c["type"], c["tmdb_id"]) for c in featured}
    mobile = _mobile_prefs(settings)
    replaced = _clear_test_mode(mobile)

    async def visible(s: list[dict]) -> list[dict]:
        cards = sort_out_dislikes([c for c in clean(s) if (c["type"], c["tmdb_id"]) not in in_featured], counts)
        return [c for c in await _enrich(db, user_id, cards) if not mobile_for_you.should_hide(c)]

    for_you = await visible(stack)
    if not for_you:
        # Swiped through: a new stack right away.
        _remember_shown(mobile, stack)
        new = await _build_stack(db, user_id, mobile, prefs, tmdb_key, lang, lists)
        if new:
            mobile["for_you_stack"] = {"key": _stack_key(prefs, lang), "cards": new}
            stack = new
            replaced = True
            for_you = await visible(stack)
    if settings is not None:
        newly_shown = _remember_shown(mobile, stack)
        if newly_shown or replaced:
            _save_mobile(settings, mobile)
            await db.commit()

    # Trailers as standalone files (without YouTube's buttons): what is fetched is marked, the rest is fetched.
    mobile_trailer_files.mark(featured)
    mobile_trailer_files.mark(for_you)
    mobile_trailer_files.prepare(
        [c.get("trailer") for c in featured + for_you],
        # The names are shown in Settings, in both languages (resolved in mobile_trailer_files.status).
        {c["trailer"]: {"sv": f"{sv} · {c.get('title') or ''}", "en": f"{en} · {c.get('title') or ''}"}
         for (sv, en), cards in ((("För dig", "For you"), for_you), (("Utvalt", "Featured"), featured))
         for c in cards if c.get("trailer")},
    )
    from routers.mobile_home import stack_controls_for
    ui = language_of(mobile)
    out = {"featured": localize_cards(featured, ui), "for_you": localize_cards(for_you, ui), "stack_total": len(stack), "stack_controls": stack_controls_for(mobile),
           "trailer_sound": bool(mobile.get("trailer_sound")), "stack_autoplay": bool(mobile.get("stack_autoplay"))}
    for name in ("popular_movies", "popular_series", "in_cinemas_soon", "new_series"):
        out[name] = await _enrich(db, user_id, sort_out_dislikes(clean(lists.get(name, [])), counts))
    out["has_seeds"] = lists["has_seeds"]
    return out


# ── Prewarm: Explore and trailers are built in the background ────────────────
# When Home is opened (and then every hour while the app is running) Explore is built in the
# background, so that a new Featured and a new stack, and their trailers, are downloaded
# before I go there.

PREWARM_MIN_SEC = 20 * 60       # not more often than this per user
PREWARM_LOOP_SEC = 60 * 60
_last_built: dict[int, float] = {}
_prewarm_tasks: set = set()
_loop_running = False


def prewarm(user_id: int) -> None:
    """Builds Explore in the background unless it was done recently. Does not wait."""
    global _loop_running
    now = time.monotonic()
    if now - _last_built.get(user_id, -1e9) >= PREWARM_MIN_SEC:
        _last_built[user_id] = now
        _start(_prewarm_one(user_id))
    if not _loop_running:
        _loop_running = True
        _start(_loop())


def _start(coro) -> None:
    """Starts a background task and keeps a reference to it until it is done."""
    t = asyncio.create_task(coro)
    _prewarm_tasks.add(t)
    t.add_done_callback(_prewarm_tasks.discard)


async def _prewarm_one(user_id: int) -> None:
    try:
        async with AsyncSessionLocal() as db:
            await _build_explore(db, user_id)
    except Exception:  # noqa: BLE001 – the background must never bring the app down
        logger.exception("[mobile] Prewarming Explore failed")


async def _loop() -> None:
    while True:
        await asyncio.sleep(PREWARM_LOOP_SEC)
        for uid in list(_last_built):
            _last_built[uid] = time.monotonic()
            await _prewarm_one(uid)


# ── Not interested (U9) ──────────────────────────────────────────────────────

MAX_NOT_INTERESTED = 500


def _not_interested(settings) -> list[dict]:
    return list(_mobile_prefs(settings).get("not_interested") or [])


def _save_not_interested(settings, items: list[dict]) -> None:
    mobile = _mobile_prefs(settings)
    mobile["not_interested"] = items[-MAX_NOT_INTERESTED:]
    _save_mobile(settings, mobile)


class NotInterestedIn(BaseModel):
    type: str = Field(..., pattern=r"^(movie|series)$")
    tmdb_id: int = Field(..., gt=0)
    genres: list[int] = Field(default_factory=list, max_length=12)


@router.post("/not-interested")
async def not_interested(
    body: NotInterestedIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings_or_404(db, current_user.id)
    k = key_for(body.type, body.tmdb_id)
    items = [e for e in _not_interested(settings) if e.get("key") != k]
    items.append({"key": k, "genres": body.genres})
    _save_not_interested(settings, items)
    await db.commit()
    return {"not_interested": True}


@router.delete("/not-interested")
async def undo_not_interested(
    type_: str = Query(..., alias="type", pattern=r"^(movie|series)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _user_settings(db, current_user.id)
    if settings is not None:
        k = key_for(type_, tmdb_id)
        _save_not_interested(settings, [e for e in _not_interested(settings) if e.get("key") != k])
        await db.commit()
    return {"not_interested": False}


# ── Phase 3: the swipes in the stack as signals ──────────────────────────────

def _signals(settings) -> list[dict]:
    return list(_mobile_prefs(settings).get("for_you_signals") or [])


def _save_signals(settings, signals: list[dict]) -> None:
    mobile = _mobile_prefs(settings)
    mobile["for_you_signals"] = signals
    _save_mobile(settings, mobile)


def _forget_lists(user_id: int) -> None:
    """New seeds: the TMDB lists are rebuilt on the next visit."""
    for k in [k for k in _cache if k[0] == user_id]:
        _cache.pop(k, None)


class SignalIn(BaseModel):
    type: str = Field(..., pattern=r"^(movie|series)$")
    tmdb_id: int = Field(..., gt=0)
    action: str = Field(..., pattern=r"^(request|watchlist|not_interested)$")
    title: str = Field("", max_length=200)
    genres: list[int] = Field(default_factory=list, max_length=12)


@router.post("/for-you/signal")
async def for_you_signal(
    body: SignalIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """A swipe in the stack: Request, Watchlist or No thanks (test mode sends none)."""
    settings = await _settings_or_404(db, current_user.id)
    new = {
        "key": key_for(body.type, body.tmdb_id), "type": body.type, "tmdb_id": body.tmdb_id,
        "title": body.title, "action": body.action, "genres": body.genres,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _save_signals(settings, mobile_for_you.add_signal(_signals(settings), new))
    await db.commit()
    if body.action != "not_interested":
        _forget_lists(current_user.id)
    return {"signal": True}


@router.delete("/for-you/signal")
async def undo_for_you_signal(
    type_: str = Query(..., alias="type", pattern=r"^(movie|series)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _user_settings(db, current_user.id)
    if settings is not None:
        k = key_for(type_, tmdb_id)
        before = _signals(settings)
        after = [sg for sg in before if sg.get("key") != k]
        if len(after) != len(before):
            _save_signals(settings, after)
            await db.commit()
            _forget_lists(current_user.id)
    return {"signal": False}


@router.post("/for-you/reset")
async def reset_for_you(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Removes Watchlist and Not interested for everything shown in the stack.
    Titles were only put in the stack if they were not already in the watchlist or dismissed, so
    those choices come from here. Requests to Radarr and Sonarr are left untouched."""
    settings = await _settings_or_404(db, current_user.id)
    mobile = _mobile_prefs(settings)
    keys = set(mobile.get("for_you_shown") or [])
    keys |= {key_for(c["type"], c["tmdb_id"]) for c in (mobile.get("for_you_stack") or {}).get("cards") or []}
    dismissed = _not_interested(settings)
    remaining = [e for e in dismissed if e.get("key") not in keys]
    not_interested_removed = len(dismissed) - len(remaining)
    _save_not_interested(settings, remaining)
    _save_signals(settings, [sg for sg in _signals(settings) if sg.get("key") not in keys])
    await db.commit()

    watchlist_removed = 0
    watchlist = await get_watchlist(db, current_user.id)
    if watchlist and keys:
        from routers.lists import remove_list_item
        rows = (await db.execute(
            select(ListItem.id, Media.tmdb_id, Media.media_type).join(Media, Media.id == ListItem.media_id).where(
                ListItem.list_id == watchlist.id, ListItem.season_number.is_(None),
            )
        )).all()
        for item_id, tmdb_id, mt in rows:
            type_ = "movie" if mt == MediaType.movie else "series"
            if key_for(type_, tmdb_id) in keys:
                await remove_list_item(watchlist.id, item_id, db=db, current_user=current_user)
                watchlist_removed += 1
    return {"watchlist_removed": watchlist_removed, "not_interested_removed": not_interested_removed}


# ── Search and person ────────────────────────────────────────────────────────

_SELF_ROLE = re.compile(r"^(self|himself|herself|themselves)\b", re.I)


@router.get("/search")
async def search(
    q: str = Query(..., min_length=2, max_length=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.media import get_user_tmdb_key
    lang = await get_user_metadata_language(db, current_user.id)
    api_key = await get_user_tmdb_key(db, current_user.id)
    try:
        data = await tmdb.search_multi(q, api_key=api_key, language=lang)
    except Exception:
        raise HTTPException(status_code=502, detail=pick(await user_language(db, current_user.id),
                                                         "Sökningen mot TMDB misslyckades", "The TMDB search failed"))
    titles: list[dict] = []
    people: list[dict] = []
    results = data.get("results", [])[:30]
    # People first only when TMDB itself ranks a person highest (e.g. "villeneuve").
    people_first = bool(results) and results[0].get("media_type") == "person"
    for r in results:
        if r.get("media_type") == "person":
            if not people_first and (r.get("popularity") or 0) < MIN_PERSON_POPULARITY:
                continue
            known = [n for x in (r.get("known_for") or []) if (n := x.get("title") or x.get("name"))]
            people.append({
                "id": r["id"],
                "name": r.get("name") or "",
                "image": r.get("profile_path"),
                "known_for": known[:3],
                "department": r.get("known_for_department"),
            })
        elif (c := card_from_tmdb(r)) is not None:
            c.pop("overview", None)
            titles.append(c)
    await _enrich(db, current_user.id, titles)
    return {"titles": titles[:20], "people": people[:5 if people_first else 2], "people_first": people_first}


@router.get("/person/{person_id}")
async def person(
    person_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.media import get_user_tmdb_key
    api_key = await get_user_tmdb_key(db, current_user.id)
    try:
        p = await tmdb.get_person(person_id, api_key=api_key)
    except Exception:
        raise HTTPException(status_code=404, detail=pick(await user_language(db, current_user.id),
                                                         "Personen hittades inte", "Person not found"))
    cc = p.get("combined_credits") or {}
    # Roles where the person plays themselves (galas, documentaries about others) don't count.
    roles = [c for c in (cc.get("cast") or []) if not _SELF_ROLE.match((c.get("character") or "").strip())]
    roles += [c for c in (cc.get("crew") or []) if c.get("job") in ("Director", "Creator")]
    seen: set[tuple[str, int]] = set()
    titles: list[dict] = []
    for r in sorted(roles, key=lambda r: -(r.get("popularity") or 0)):
        c = card_from_tmdb(r)
        if not c or (c["type"], c["tmdb_id"]) in seen or not c["poster"]:
            continue
        # Talk shows and galas where the person only guests take over the list otherwise.
        if excluded_genre(r):
            continue
        seen.add((c["type"], c["tmdb_id"]))
        c.pop("overview", None)
        titles.append(c)
        if len(titles) >= 40:
            break
    await _enrich(db, current_user.id, titles)
    return {
        "id": person_id,
        "name": p.get("name") or "",
        "image": p.get("profile_path"),
        "department": p.get("known_for_department"),
        "titles": titles,
    }


# ── Title page ───────────────────────────────────────────────────────────────

def _names_only(items, max_count: int) -> list[str]:
    return [x.get("name") for x in (items or [])[:max_count] if x.get("name")]


async def _watchlist_entry(db: AsyncSession, user_id: int, media_id: int | None) -> dict:
    watchlist = await get_watchlist(db, user_id)
    if not watchlist:
        return {"list_id": None, "item_id": None}
    item_id = None
    if media_id:
        item_id = (await db.execute(
            select(ListItem.id).where(
                ListItem.list_id == watchlist.id, ListItem.media_id == media_id, ListItem.season_number.is_(None),
            ).limit(1)
        )).scalar_one_or_none()
    return {"list_id": watchlist.id, "item_id": item_id}


async def _watched_episodes(db: AsyncSession, user_id: int, show_id: int) -> dict[int, set[int]]:
    out: dict[int, set[int]] = {}
    for sn, en in (await db.execute(
        select(Media.season_number, Media.episode_number)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            Media.show_id == show_id,
            Media.media_type == MediaType.episode,
        )
        .distinct()
    )).all():
        if sn is not None and en is not None:
            out.setdefault(sn, set()).add(en)
    return out


async def _season_ratings(db: AsyncSession, user_id: int, media_id: int | None) -> dict[int, float]:
    if not media_id:
        return {}
    return {
        sn: r for sn, r in (await db.execute(
            select(Rating.season_number, Rating.rating).where(
                Rating.user_id == user_id, Rating.media_id == media_id, Rating.season_number.isnot(None),
            )
        )).all()
    }


async def _title_movie(db: AsyncSession, current_user: User, tmdb_id: int, api_key: str | None) -> dict:
    from routers.media import get_media_details
    d, ext = await asyncio.gather(
        get_media_details(type=MediaType.movie, tmdb_id=tmdb_id, db=db, current_user=current_user),
        _external(api_key, "movie", tmdb_id),
    )
    media_id = d.get("id")
    if not media_id:
        media_id = (await db.execute(
            select(Media.id).where(Media.tmdb_id == tmdb_id, Media.media_type == MediaType.movie).limit(1)
        )).scalar_one_or_none()
    return {
        "type": "movie",
        "tmdb_id": tmdb_id,
        "media_id": media_id,
        "title": d.get("title") or "",
        "original_title": d.get("original_title"),
        "year": year_of(d.get("release_date")),
        "date": d.get("release_date"),
        "runtime": d.get("runtime"),
        "genres": d.get("genres") or [],
        "overview": d.get("overview") or "",
        "tagline": d.get("tagline"),
        "poster": d.get("poster_path"),
        "backdrop": d.get("backdrop_path"),
        "directors": [x.get("name") for x in (d.get("directors") or []) if x.get("name")],
        "cast": _names_only(d.get("cast"), 6),
        "ratings": ext,
        "tmdb_rating": d.get("tmdb_rating"),
        "my_rating": d.get("user_rating"),
        "status": status_for({"collection_pct": d.get("collection_pct"), "in_library_collection": bool(d.get("library")),
                              "is_monitored": d.get("is_monitored")}),
        "watched": bool(d.get("watched")),
        "last_watched_at": d.get("last_watched_at"),
        "watchlist": await _watchlist_entry(db, current_user.id, media_id),
        "imdb_id": d.get("imdb_id"),
    }


async def _title_series(db: AsyncSession, current_user: User, tmdb_id: int, api_key: str | None) -> dict:
    from routers.shows import get_show
    d, ext = await asyncio.gather(
        get_show(series_tmdb_id=tmdb_id, db=db, current_user=current_user),
        _external(api_key, "show", tmdb_id),
    )
    show_id = d.get("id")
    series_media_id = (await db.execute(
        select(Media.id).where(Media.tmdb_id == tmdb_id, Media.media_type == MediaType.series).limit(1)
    )).scalar_one_or_none()
    watched = await _watched_episodes(db, current_user.id, show_id) if show_id else {}
    season_ratings = await _season_ratings(db, current_user.id, series_media_id)
    today = date.today().isoformat()
    states = d.get("season_states") or {}
    seasons = []
    for meta in sorted(d.get("seasons_meta") or [], key=lambda s: s.get("season_number") or 0):
        sn = meta.get("season_number")
        if not sn:
            continue
        watched_in_season = watched.get(sn, set())
        episodes = []
        for e in (d.get("seasons") or {}).get(f"season_{sn}", []):
            en = e.get("episode_number")
            episodes.append({
                "number": en,
                "title": e.get("title") or "",
                "date": e.get("release_date"),
                "aired": bool(e.get("release_date") and e["release_date"] <= today),
                "watched": en in watched_in_season,
                "runtime": e.get("runtime"),
            })
        state = states.get(sn) or states.get(str(sn)) or {}
        seasons.append({
            "number": sn,
            "name": meta.get("name"),
            "year": year_of(meta.get("air_date")),
            "episode_count": meta.get("episode_count") or len(episodes),
            "watched_count": len(watched_in_season),
            "in_jellyfin": (state.get("collection_pct") or 0) > 0,
            "my_rating": season_ratings.get(sn),
            "episodes": episodes,
        })
    return {
        "type": "series",
        "tmdb_id": tmdb_id,
        "tvdb_id": d.get("tvdb_id"),
        "media_id": series_media_id,
        "title": d.get("title") or "",
        "original_title": d.get("original_title"),
        "year": year_of(d.get("first_air_date")),
        "end_year": year_of(d.get("last_air_date")) if d.get("status") in ("Ended", "Canceled") else None,
        "ongoing": d.get("status") in ("Returning Series", "In Production"),
        "genres": d.get("genres") or [],
        "overview": d.get("overview") or "",
        "tagline": d.get("tagline"),
        "poster": d.get("poster_path"),
        "backdrop": d.get("backdrop_path"),
        "created_by": _names_only(d.get("created_by"), 3),
        "cast": _names_only(d.get("cast"), 6),
        "ratings": ext,
        "tmdb_rating": d.get("tmdb_rating"),
        "my_rating": d.get("user_rating"),
        "status": status_for({"collection_pct": d.get("collection_pct"), "is_monitored": d.get("is_monitored")}),
        "watched": bool(d.get("watched")),
        "last_watched_at": d.get("last_watched_at"),
        "seasons": seasons,
        "watchlist": await _watchlist_entry(db, current_user.id, series_media_id),
        "imdb_id": d.get("imdb_id"),
    }


@router.get("/title/{type}/{tmdb_id}")
async def title(
    tmdb_id: int,
    type_: str = Path(..., alias="type"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    if type_ not in ("movie", "series"):
        raise HTTPException(status_code=400, detail=pick(await user_language(db, current_user.id),
                                                         "typ ska vara film eller serie", "type must be movie or series"))
    api_key = await external_ratings.resolve_api_key(db, current_user.id)
    if type_ == "movie":
        return await _title_movie(db, current_user, tmdb_id, api_key)
    return await _title_series(db, current_user, tmdb_id, api_key)


# ── More on the title page (T6, T7) ──────────────────────────────────────────

MAX_MORE = 12


def director_movies(crew: list[dict], exclude: int, max_count: int = MAX_MORE) -> list[dict]:
    """T7 "More from the director": movies the person directed, best known first."""
    seen_ids: set[int] = set()
    out = []
    for c in sorted(crew or [], key=lambda c: -(c.get("vote_count") or 0)):
        if c.get("job") != "Director" or c.get("id") in seen_ids or c.get("id") == exclude:
            continue
        if (c.get("vote_count") or 0) < 200 or not c.get("poster_path"):
            continue
        seen_ids.add(c["id"])
        if (card := card_from_tmdb(c, "movie")):
            out.append(card)
        if len(out) >= max_count:
            break
    return out


@router.get("/title/{type}/{tmdb_id}/more")
async def title_more(
    tmdb_id: int,
    type_: str = Path(..., alias="type"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Trailer, similar titles and more from the director. Fetched after the page is shown."""
    if type_ not in ("movie", "series"):
        raise HTTPException(status_code=400, detail=pick(await user_language(db, current_user.id),
                                                         "typ ska vara film eller serie", "type must be movie or series"))
    from routers.media import get_user_tmdb_key
    api_key = await get_user_tmdb_key(db, current_user.id)
    lang = await get_user_metadata_language(db, current_user.id)
    kind = "movie" if type_ == "movie" else "tv"
    params = {"language": lang} if lang else None

    async def fetch(path: str, p: dict | None = params) -> dict:
        try:
            return await tmdb._get(f"{tmdb.TMDB_BASE}/{path}", headers=tmdb.get_headers(api_key), params=p) or {}
        except Exception:
            return {}

    videos, recs, credits = await asyncio.gather(
        fetch(f"{kind}/{tmdb_id}/videos", None),
        fetch(f"{kind}/{tmdb_id}/recommendations"),
        fetch(f"movie/{tmdb_id}/credits", None) if type_ == "movie" else asyncio.sleep(0, {}),
    )
    trailer = mobile_for_you.best_trailer(videos.get("results") or [], lang)

    similar = [c for r in (recs.get("results") or []) if good_suggestion(r) and (c := card_from_tmdb(r, type_))][:MAX_MORE]

    director = None
    directors = [c for c in (credits.get("crew") or []) if c.get("job") == "Director"]
    if directors:
        person_credits = await fetch(f"person/{directors[0]['id']}/movie_credits")
        movies = director_movies(person_credits.get("crew") or [], tmdb_id)
        if movies:
            director = {"name": directors[0].get("name") or "", "id": directors[0]["id"],
                        "cards": await _enrich(db, current_user.id, movies)}

    # The trailer is downloaded right away (ahead of the queue), so that it has time to become a
    # standalone file before I tap it.
    trailer_out = None
    if trailer:
        name = trailer.get("name") or "Trailer"
        mobile_trailer_files.fetch_one(trailer["key"], {"sv": f"Titelsidan · {name}", "en": f"Title page · {name}"})
        trailer_out = {"youtube": trailer["key"], "name": trailer.get("name") or "Trailer",
                       **mobile_trailer_files.state(trailer["key"])}

    return {
        "trailer": trailer_out,
        "similar": await _enrich(db, current_user.id, similar),
        "director": director,
    }


async def _external_raw(api_key: str | None, media_type: str, tmdb_id: int) -> dict:
    """All sources for a title, in a session of its own so that the calls can run in parallel."""
    try:
        async with AsyncSessionLocal() as s:
            return await external_ratings.get_ratings(s, api_key, media_type, tmdb_id)
    except Exception:
        return {}


async def _external(api_key: str | None, media_type: str, tmdb_id: int) -> dict | None:
    """T2 on the title page: waits for MDBList (at most 4 s) in a session of its own."""
    return external_ratings_out(await _external_raw(api_key, media_type, tmdb_id))


# ── Watchlist: add and remove by type and TMDB id ────────────────────────────

class WatchlistIn(BaseModel):
    type: str = Field(..., pattern=r"^(movie|series)$")
    tmdb_id: int = Field(..., gt=0)


@router.post("/watchlist")
async def add_to_watchlist(
    body: WatchlistIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.lists import ListItemAdd, add_list_item
    watchlist = await get_or_create_watchlist(db, current_user.id)
    await db.commit()
    mt = MediaType.movie if body.type == "movie" else MediaType.series
    try:
        await add_list_item(watchlist.id, ListItemAdd(tmdb_id=body.tmdb_id, media_type=mt), db=db, current_user=current_user)
    except HTTPException as e:
        if e.status_code != 409:  # already in the list counts as done
            raise
    return {"in_watchlist": True}


@router.delete("/watchlist")
async def remove_from_watchlist(
    type_: str = Query(..., alias="type", pattern=r"^(movie|series)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.lists import remove_list_item
    watchlist = await get_watchlist(db, current_user.id)
    if watchlist:
        mt = MediaType.movie if type_ == "movie" else MediaType.series
        item_ids = (await db.execute(
            select(ListItem.id).join(Media, Media.id == ListItem.media_id).where(
                ListItem.list_id == watchlist.id, ListItem.season_number.is_(None),
                Media.tmdb_id == tmdb_id, Media.media_type == mt,
            )
        )).scalars().all()
        for item_id in item_ids:
            await remove_list_item(watchlist.id, item_id, db=db, current_user=current_user)
    return {"in_watchlist": False}
