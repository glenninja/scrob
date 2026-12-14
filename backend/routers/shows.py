import asyncio
import time
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy import select, func, case, and_
from sqlalchemy.orm import aliased

from models.events import WatchEvent
from models.collection import Collection
from models.ratings import Rating
from models.lists import List as UserList, ListItem

from db import get_db, engine
from models.media import Media
from models.base import MediaType
from models.show import Show as ShowModel
from models.users import User, UserSettings
from models.episode_order import UserShowEpisodeOrder
from models.rewatch import RewatchProgress
from routers.media import format_media, get_user_tmdb_key, check_tmdb_key, enrich_with_state, _extract_show_content_rating, get_where_to_watch, require_anon_nav_allowed

from dependencies import get_optional_user_or_api_key, ANON_USER_ID
from core import tmdb
from core import tvdb as tvdb_client
from core.episode_order import (
    get_default_episode_order,
    series_tmdb_ids_for_media,
    get_episode_order,
    reconcile_divergent_episode_media,
    series_tmdb_ids_with_preference,
    season_rating_order_values,
    ORDER_AIRED,
    normalize_order_key,
    is_aired_order,
    build_order_positions,
    get_position_maps,
    _tvdb_season_type,
)
from core.enrichment import (
    is_ghost_candidate,
    unreferenced_media_ids,
)
from core.watch_stats import get_watch_stats
from core.rewatch import (
    capped_season_episode_counts,
    total_aired_episodes,
    get_active_rewatch,
    get_rewatch_progress_media_ids,
)
from core.translations import (
    get_user_metadata_language,
    get_media_translations,
    upsert_show_translation,
    apply_media_translations,
)

router = APIRouter()


async def get_user_tvdb_key(db: AsyncSession, user_id: int) -> str | None:
    """Resolve the effective TVDB key (personal override, else server-wide) and
    register its subscriber PIN with the TVDB client so every downstream request
    for that key sends it on /login (#322/#325)."""
    from core import tvdb
    from models.global_settings import GlobalSettings
    result = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    s = result.scalar_one_or_none()
    if s and s.tvdb_api_key:
        tvdb.set_subscriber_pin(s.tvdb_api_key, s.tvdb_subscriber_pin)
        return s.tvdb_api_key
    gs_result = await db.execute(select(GlobalSettings).where(GlobalSettings.id == 1))
    gs = gs_result.scalar_one_or_none()
    if gs and gs.tvdb_api_key:
        tvdb.set_subscriber_pin(gs.tvdb_api_key, gs.tvdb_subscriber_pin)
        return gs.tvdb_api_key
    return None


def format_show(show: ShowModel) -> dict:
    return {
        "id": show.id,
        "tmdb_id": show.tmdb_id,
        "tvdb_id": show.tvdb_id,
        "type": "series",
        "title": show.title,
        "original_title": show.original_title,
        "overview": show.overview,
        "poster_path": show.poster_path,
        "backdrop_path": show.backdrop_path,
        "tmdb_rating": show.tmdb_rating,
        "status": show.status,
        "tagline": show.tagline,
        "first_air_date": show.first_air_date,
        "last_air_date": show.last_air_date,
        "genres": [g["name"] if isinstance(g, dict) else g for g in (show.tmdb_data or {}).get("genres", [])],
        "seasons_meta": (show.tmdb_data or {}).get("seasons", []),
        "original_language": (show.tmdb_data or {}).get("original_language"),
        "adult": (show.tmdb_data or {}).get("adult", False),
    }


async def _apply_order_to_show(
    db: AsyncSession,
    user_id: int,
    series_tmdb_id: int,
    order_key: str,
    *,
    order_label: str | None = None,
    tmdb_api_key: str | None = None,
    tvdb_api_key: str | None = None,
    force: bool = False,
    on_progress=None,
) -> tuple[dict | None, int | None]:
    """Put one show on one order for one user: build the positions that order
    needs and point the preference row at it. Shared by the per-show switch,
    the bulk apply and the post-sync hook so all three leave a show in the
    same state. Returns (position summary, tvdb id), both None for aired
    order, which needs neither."""
    if is_aired_order(order_key):
        # Aired order needs no positions, but it is still stored as a row
        # rather than as the absence of one: "deliberately put back on aired
        # order" has to be distinguishable from "never chose", or the
        # post-sync default would re-map the first case behind the user's
        # back (#379 review). Every reader normalises, so an aired row and no
        # row behave identically everywhere else.
        preference = await get_episode_order(db, user_id, series_tmdb_id)
        if preference:
            preference.episode_order = ORDER_AIRED
            preference.order_label = order_label
        else:
            db.add(UserShowEpisodeOrder(
                user_id=user_id,
                series_tmdb_id=series_tmdb_id,
                episode_order=ORDER_AIRED,
                order_label=order_label,
                tvdb_id=None,
            ))
        return None, None

    show_result = await db.execute(
        select(ShowModel).where(ShowModel.tmdb_id == series_tmdb_id)
    )
    local_show = show_result.scalar_one_or_none()

    summary = await build_order_positions(
        db, series_tmdb_id, order_key,
        show=local_show,
        tmdb_api_key=tmdb_api_key,
        tvdb_api_key=tvdb_api_key,
        force=force,
        on_progress=on_progress,
    )

    # `build_order_positions` may have resolved and set the tvdb id on
    # local_show; pick it up for the preference row.
    tvdb_id = local_show.tvdb_id if local_show else None

    preference = await get_episode_order(db, user_id, series_tmdb_id)
    if preference:
        preference.episode_order = order_key
        preference.order_label = order_label
        preference.tvdb_id = tvdb_id
    else:
        db.add(UserShowEpisodeOrder(
            user_id=user_id,
            series_tmdb_id=series_tmdb_id,
            episode_order=order_key,
            order_label=order_label,
            tvdb_id=tvdb_id,
        ))

    if local_show and order_key.startswith("tvdb:") and tvdb_id:
        # #162: TMDB<->TVDB positions are now known - merge any episode
        # previously tracked under the "wrong" (TVDB-native) numbering
        # into its canonical TMDB-numbered row.
        await reconcile_divergent_episode_media(db, local_show)

    return summary, tvdb_id


# One attempt per (user, show) per TTL for the post-sync hook below, whatever
# its outcome. A show the default can't be applied to - TVDB has no match for
# it, a request died - would otherwise re-run its whole per-episode resolution
# on the next sync that sees it, for a result that is not going to change
# within minutes. Per-process, like the webhook guards in core/episode_order.
_DEFAULT_ORDER_ATTEMPT_TTL = 24 * 60 * 60
_default_order_attempts: dict[tuple[int, int], float] = {}


def _claim_default_order_attempt(user_id: int, series_tmdb_id: int) -> bool:
    """True if this (user, show) hasn't been tried within the TTL, claiming it
    for this run."""
    now = time.monotonic()
    for key, deadline in list(_default_order_attempts.items()):
        if deadline <= now:
            _default_order_attempts.pop(key, None)
    key = (user_id, series_tmdb_id)
    if _default_order_attempts.get(key, 0) > now:
        return False
    _default_order_attempts[key] = now + _DEFAULT_ORDER_ATTEMPT_TTL
    return True


async def apply_default_episode_order_to_new_shows(user_id: int, new_media_ids: set[int]) -> None:
    """Fire-and-forget hook for the end of a sync: put the shows this sync just
    added on the user's default order.

    Scoped to what the sync added, and skipping shows that already have a
    preference row (an explicit aired-order choice is stored as a row too), so
    a choice the user made on purpose is never re-mapped behind their back."""
    if not new_media_ids:
        return

    async_session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with async_session() as db:
            order_key = await get_default_episode_order(db, user_id)
            if is_aired_order(order_key):
                # Aired order is what a show without a preference row already
                # behaves as - nothing to write.
                return
            tmdb_api_key, tvdb_api_key = await asyncio.gather(
                get_user_tmdb_key(db, user_id), get_user_tvdb_key(db, user_id),
            )
            if not check_tmdb_key(tmdb_api_key):
                return
            if order_key.startswith("tvdb:") and not tvdb_api_key:
                return
            already_chosen = await series_tmdb_ids_with_preference(db, user_id)
            pending = [
                sid for sid in await series_tmdb_ids_for_media(db, new_media_ids)
                if sid not in already_chosen and _claim_default_order_attempt(user_id, sid)
            ]
            if not pending:
                return

        for series_tmdb_id in pending:
            async with async_session() as db:
                try:
                    await _apply_order_to_show(
                        db, user_id, series_tmdb_id, order_key,
                        tmdb_api_key=tmdb_api_key, tvdb_api_key=tvdb_api_key,
                    )
                    await db.commit()
                except Exception as exc:
                    await db.rollback()
                    print(f"Default episode order: show tmdb={series_tmdb_id} skipped ({exc})")
    except Exception as exc:
        print(f"Default episode order for user {user_id} failed: {exc}")


async def _tvdb_season_art(
    db: AsyncSession, user_id: int, order_key: str, tvdb_id: int | None,
) -> dict[int, dict]:
    """{display_season_number: {"poster_path", "name", "air_date"}} from
    TheTVDB's own season list for a `tvdb:*` order's season type - TVDB keeps
    separate season entries (with their own artwork) per type, so a DVD or
    absolute-order season has a real poster rather than the show's. Empty
    for non-TVDB orders, no TVDB key, no TVDB id, or a failed fetch; callers
    treat it as an optional overlay."""
    if not order_key.startswith("tvdb:") or not tvdb_id:
        return {}
    tvdb_api_key = await get_user_tvdb_key(db, user_id)
    if not tvdb_api_key:
        return {}
    try:
        raw = await tvdb_client.get_series(int(tvdb_id), tvdb_api_key)
    except Exception:
        return {}
    wanted = _tvdb_season_type(order_key)
    # TVDB fills artwork/names in on the official seasons far more often than
    # on the DVD/absolute/... entries (checked against Reacher: every official
    # season has a poster, only DVD S1 does), so each field falls back to the
    # official season with the same number before the caller falls back to
    # the show poster.
    typed: dict[int, dict] = {}
    official: dict[int, dict] = {}
    for s in raw.get("seasons") or []:
        stype = s.get("type") or {}
        if s.get("number") is None:
            continue
        entry = {
            "poster_path": tvdb_client._image_url(s.get("image")),
            "name": s.get("name"),
            "air_date": s.get("premiereDate"),
        }
        if stype.get("type") == "official":
            official[int(s["number"])] = entry
        matches = str(stype.get("id")) == wanted if wanted.isdigit() else stype.get("type") == wanted
        if matches:
            typed[int(s["number"])] = entry
    art: dict[int, dict] = {}
    for number in set(typed) | set(official):
        t = typed.get(number) or {}
        o = official.get(number) or {}
        art[number] = {k: t.get(k) or o.get(k) for k in ("poster_path", "name", "air_date")}
    return art


def _remap_show_seasons(payload: dict, by_canonical: dict, season_art: dict[int, dict] | None = None) -> None:
    """Rewrite a get_show payload's `seasons` dict and `seasons_meta` list into a
    non-aired ordering, in place. `by_canonical` maps
    (canonical_season, canonical_episode) -> ShowEpisodePosition. Episodes the
    ordering doesn't place are dropped from the season view (rare - a provider
    ordering that omits an episode). `season_art` (see _tvdb_season_art)
    supplies per-display-season poster/name/air_date; without it the show
    poster stands in."""
    from collections import defaultdict
    season_art = season_art or {}

    remapped: dict[int, list] = defaultdict(list)
    for eps in (payload.get("seasons") or {}).values():
        for ep in eps:
            pos = by_canonical.get((ep.get("season_number"), ep.get("episode_number")))
            if not pos:
                continue
            remapped[pos.display_season].append({
                **ep,
                "canonical_season_number": ep.get("season_number"),
                "canonical_episode_number": ep.get("episode_number"),
                "season_number": pos.display_season,
                "episode_number": pos.display_episode,
            })
    for lst in remapped.values():
        lst.sort(key=lambda e: e["episode_number"])
    payload["seasons"] = {f"season_{k}": v for k, v in sorted(remapped.items())}

    counts: dict[int, int] = defaultdict(int)
    for pos in by_canonical.values():
        counts[pos.display_season] += 1
    payload["seasons_meta"] = [
        {
            "season_number": ds,
            "name": (season_art.get(ds) or {}).get("name") or f"Season {ds}",
            "overview": None,
            "poster_path": (season_art.get(ds) or {}).get("poster_path") or payload.get("poster_path"),
            "episode_count": count,
            "air_date": (season_art.get(ds) or {}).get("air_date"),
        }
        for ds, count in sorted(counts.items())
    ]
    # Episode cards inside a season inherit that season's poster where the
    # aired-order view would have used the TMDB season poster.
    for ds, eps in remapped.items():
        poster = (season_art.get(ds) or {}).get("poster_path")
        if not poster:
            continue
        for ep in eps:
            if not ep.get("poster_path") or ep.get("poster_path") == payload.get("poster_path"):
                ep["poster_path"] = poster


@router.get("/{series_tmdb_id}")
async def get_show(
    series_tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user_or_api_key),
):
    if current_user is None:
        await require_anon_nav_allowed(db)
    effective_user_id = current_user.id if current_user else ANON_USER_ID

    settings_q = await db.execute(select(UserSettings).where(UserSettings.user_id == effective_user_id))
    _show_settings = settings_q.scalar_one_or_none()
    dropped_show_ids = set(_show_settings.dropped_shows or []) if _show_settings else set()

    # 1. Try to find locally
    show_result = await db.execute(
        select(ShowModel).where(ShowModel.tmdb_id == series_tmdb_id)
    )
    show = show_result.scalar_one_or_none()
    order_preference = await get_episode_order(db, effective_user_id, series_tmdb_id)
    selected_episode_order = normalize_order_key(
        order_preference.episode_order if order_preference else None
    )
    selected_order_label = order_preference.order_label if order_preference else None
    order_positions_by_canonical: dict = {}
    if not is_aired_order(selected_episode_order):
        order_positions_by_canonical, _ = await get_position_maps(
            db, series_tmdb_id, selected_episode_order
        )

    if show:
        # Fetch local episodes
        episodes_result = await db.execute(
            select(Media)
            .where(Media.media_type == MediaType.episode)
            .where(Media.show_id == show.id)
            .order_by(Media.season_number.asc(), Media.episode_number.asc())
        )
        episodes = episodes_result.scalars().all()

        # #581: under TMDB aired order on a TMDB-canonical show, hide
        # unreferenced TVDB-sourced rows - they have no TMDB counterpart and
        # would only show as dead ghost episodes.
        if (
            show.tmdb_id is not None
            and show.canonical_source != "tvdb"
            and is_aired_order(selected_episode_order)
        ):
            ghosts = [ep for ep in episodes if is_ghost_candidate(ep)]
            if ghosts:
                hidden = await unreferenced_media_ids(db, [ep.id for ep in ghosts])
                if hidden:
                    episodes = [ep for ep in episodes if ep.id not in hidden]

        seasons_meta = {
            s["season_number"]: s for s in (show.tmdb_data or {}).get("seasons", [])
        }

        seasons: dict = {}
        for ep in episodes:
            s_num = ep.season_number or 0
            season_poster = (
                seasons_meta.get(s_num, {}).get("poster_path") or show.poster_path
            )
            ep_formatted = format_media(ep)
            ep_formatted["poster_path"] = ep.poster_path or season_poster
            seasons.setdefault(s_num, []).append(ep_formatted)

        # Fetch networks + recommendations from TMDB if key is available
        networks = []
        recommendations = []
        cast = []
        crew = []
        tmdb_extra: dict | None = None
        api_key = await get_user_tmdb_key(db, effective_user_id)
        metadata_lang = await get_user_metadata_language(db, effective_user_id)
        if check_tmdb_key(api_key):
            try:
                tmdb_extra = await tmdb.get_show(series_tmdb_id, api_key=api_key, language=metadata_lang)
                networks = [
                    {
                        "id": n["id"],
                        "name": n["name"],
                        "logo_path": tmdb.poster_url(n.get("logo_path"), size="w500")
                        if n.get("logo_path")
                        else None,
                        "origin_country": n.get("origin_country"),
                    }
                    for n in tmdb_extra.get("networks", [])
                ]
                recommendations = [
                    {
                        "id": None,
                        "tmdb_id": r["id"],
                        "type": "series",
                        "title": r.get("name") or r.get("title"),
                        "original_title": r.get("original_name")
                        or r.get("original_title"),
                        "overview": r.get("overview"),
                        "poster_path": tmdb.poster_url(r.get("poster_path")),
                        "backdrop_path": tmdb.poster_url(
                            r.get("backdrop_path"), size="w1280"
                        ),
                        "release_date": r.get("first_air_date")
                        or r.get("release_date"),
                        "tmdb_rating": r.get("vote_average"),
                        "adult": r.get("adult", False),
                    }
                    for r in tmdb_extra.get("recommendations", {}).get("results", [])[
                        :12
                    ]
                ]
                await enrich_with_state(db, effective_user_id, recommendations)
                cast = [
                    {
                        "tmdb_id": c.get("id"),
                        "name": c.get("name"),
                        "character": c.get("character"),
                        "profile_path": tmdb.poster_url(c.get("profile_path")),
                    }
                    for c in tmdb_extra.get("credits", {}).get("cast", [])[:12]
                ]
                crew = tmdb.notable_crew(tmdb_extra.get("credits", {}))
                if metadata_lang:
                    try:
                        await upsert_show_translation(
                            db, show.id, metadata_lang,
                            tmdb_extra.get("name"),
                            tmdb_extra.get("overview"),
                            tmdb_extra.get("tagline"),
                            tmdb_extra.get("poster_path"),
                        )
                        await db.commit()
                    except Exception:
                        pass
            except Exception:
                pass

        state_item: dict = {"tmdb_id": series_tmdb_id, "type": "series"}
        # Pass last_episode_to_air from the already-fetched tmdb_extra so enrich_with_state
        # doesn't make a redundant second TMDB call for the same data.
        if tmdb_extra and tmdb_extra.get("last_episode_to_air"):
            state_item["_last_episode_to_air"] = tmdb_extra["last_episode_to_air"]
        await enrich_with_state(db, effective_user_id, [state_item])

        # While a rewatch is active, "watched" for this show reads from that
        # rewatch's progress instead of full history - computed once here and
        # reused below for the season stats, top-level rewatch field, and
        # (via enrich_with_state) the show's own watched/watch_pct.
        active_rewatch = await get_active_rewatch(db, effective_user_id, show.id)

        # --- Per-season states ---
        season_states: dict = {}

        # Collected and watched episode counts per season in one query
        coll_a = aliased(Collection)
        if active_rewatch:
            watched_case = case((RewatchProgress.id.isnot(None), Media.episode_number), else_=None)
        else:
            watch_a = aliased(WatchEvent)
            watched_case = case((watch_a.id.isnot(None), Media.episode_number), else_=None)
        season_stats_query = (
            select(
                Media.season_number,
                func.count(func.distinct(
                    case((coll_a.id.isnot(None), Media.episode_number), else_=None)
                )).label("collected"),
                func.count(func.distinct(watched_case)).label("watched"),
            )
            .outerjoin(coll_a, and_(coll_a.media_id == Media.id, coll_a.user_id == effective_user_id))
        )
        if active_rewatch:
            season_stats_query = season_stats_query.outerjoin(
                RewatchProgress,
                and_(RewatchProgress.media_id == Media.id, RewatchProgress.rewatch_id == active_rewatch.id),
            )
        else:
            season_stats_query = season_stats_query.outerjoin(
                watch_a, and_(watch_a.media_id == Media.id, watch_a.user_id == effective_user_id)
            )
        season_stats_q = await db.execute(
            season_stats_query.where(
                Media.show_id == show.id,
                Media.media_type == MediaType.episode,
                Media.season_number.isnot(None),
                Media.episode_number.isnot(None),
            )
            .group_by(Media.season_number)
        )
        coll_per_season: dict = {}
        watched_per_season: dict = {}
        for sn, collected, watched in season_stats_q.all():
            coll_per_season[sn] = collected
            watched_per_season[sn] = watched

        # For a non-aired order the per-canonical-season aggregates above are in
        # the wrong buckets - grab per-episode collected/watched flags so the
        # season-group states can be re-bucketed by display season below.
        ordered_ep_state: dict[tuple[int, int], tuple[int, int]] = {}
        if order_positions_by_canonical:
            _ca = aliased(Collection)
            _wa = aliased(WatchEvent)
            per_ep_rows = (await db.execute(
                select(
                    Media.season_number, Media.episode_number,
                    func.max(case((_ca.id.isnot(None), 1), else_=0)),
                    func.max(case((_wa.id.isnot(None), 1), else_=0)),
                )
                .outerjoin(_ca, and_(_ca.media_id == Media.id, _ca.user_id == effective_user_id))
                .outerjoin(_wa, and_(_wa.media_id == Media.id, _wa.user_id == effective_user_id))
                .where(
                    Media.show_id == show.id,
                    Media.media_type == MediaType.episode,
                    Media.season_number.isnot(None),
                    Media.episode_number.isnot(None),
                )
                .group_by(Media.season_number, Media.episode_number)
            )).all()
            for cs, ce, c, w in per_ep_rows:
                ordered_ep_state[(cs, ce)] = (int(c), int(w))

        # Season user ratings (stored against the show's Media row with season_number)
        show_media_q = await db.execute(
            select(Media).where(Media.tmdb_id == series_tmdb_id, Media.media_type == MediaType.series)
        )
        show_media = show_media_q.scalar_one_or_none()
        if show_media and not show_media.adult and (tmdb_extra or {}).get("adult", False):
            show_media.adult = True
            await db.commit()
        season_ratings: dict = {}
        if show_media:
            ratings_q = await db.execute(
                select(Rating.season_number, func.max(Rating.rating))
                .where(
                    Rating.media_id == show_media.id,
                    Rating.user_id == effective_user_id,
                    Rating.season_number.isnot(None),
                    # Season ratings are stored under the ordering they were made
                    # in (NULL = aired), so read the ones for the order on screen
                    # - otherwise a rating made under DVD/TVDB order vanishes (#563).
                    (
                        Rating.episode_order.in_(season_rating_order_values(selected_episode_order))
                        if season_rating_order_values(selected_episode_order)
                        else Rating.episode_order.is_(None)
                    ),
                )
                .group_by(Rating.season_number)
            )
            season_ratings = dict(ratings_q.all())

        # Season list membership (stored against the show's Media row with season_number)
        season_list_membership: dict[int, list[int]] = {}
        if show_media:
            user_lists_q = await db.execute(select(UserList.id).where(UserList.user_id == effective_user_id))
            user_list_ids = [r[0] for r in user_lists_q.all()]
            if user_list_ids:
                season_lists_q = await db.execute(
                    select(ListItem.season_number, ListItem.list_id).where(
                        ListItem.media_id == show_media.id,
                        ListItem.season_number.isnot(None),
                        ListItem.list_id.in_(user_list_ids),
                    )
                )
                for sn_, list_id in season_lists_q.all():
                    season_list_membership.setdefault(sn_, []).append(list_id)

        # Episode counts per season from stored TMDB metadata, capped at the
        # last aired episode for shows still airing.
        season_ep_counts = capped_season_episode_counts(show, tmdb_extra)

        if order_positions_by_canonical:
            # Season-group states, re-bucketed by display season from the ordering.
            from collections import defaultdict as _dd
            agg: dict[int, list[int]] = _dd(lambda: [0, 0, 0])  # [total, collected, watched]
            for (cs, ce), pos in order_positions_by_canonical.items():
                a = agg[pos.display_season]
                a[0] += 1
                c, w = ordered_ep_state.get((cs, ce), (0, 0))
                a[1] += c
                a[2] += w
            for ds, (total, collected, watched) in agg.items():
                season_states[ds] = {
                    "in_library": collected > 0,
                    "collection_pct": min(100, int((collected / total) * 100)) if total > 0 else 0,
                    "watched": watched >= total if total > 0 else False,
                    "watch_pct": min(100, int((watched / total) * 100)) if total > 0 else 0,
                    "watch_started": watched > 0,
                    "user_rating": season_ratings.get(ds),
                    "in_lists": [],
                }
        else:
            # Build season states for all known seasons
            for sn in set(list(coll_per_season.keys()) + list(season_ep_counts.keys())):
                collected = coll_per_season.get(sn, 0)
                watched = watched_per_season.get(sn, 0)
                total = season_ep_counts.get(sn, 0)

                # Use distinct (season, episode) from user's collection for calculation
                # to be consistent with how total is calculated (unique episodes in season).
                season_states[sn] = {
                    "in_library": collected > 0,
                    "collection_pct": min(100, int((collected / total) * 100)) if total > 0 else 0,
                    "watched": watched >= total if total > 0 else False,
                    "watch_pct": min(100, int((watched / total) * 100)) if total > 0 else 0,
                    "watch_started": watched > 0,
                    "user_rating": season_ratings.get(sn),
                    "in_lists": season_list_membership.get(sn, []),
                }

        # Enhance seasons_meta with live TMDB data (id, rating, overview, air_date)
        tmdb_season_map: dict = {}
        if tmdb_extra:
            tmdb_season_map = {s["season_number"]: s for s in tmdb_extra.get("seasons", [])}
        base_seasons_meta = (show.tmdb_data or {}).get("seasons", [])
        enhanced_seasons_meta = [
            {
                **s,
                "tmdb_season_id": tmdb_season_map.get(s["season_number"], {}).get("id"),
                "tmdb_rating": tmdb_season_map.get(s["season_number"], {}).get("vote_average"),
                # Prefer live TMDB (translated) overview; fall back to DB value
                "overview": tmdb_season_map.get(s["season_number"], {}).get("overview") or s.get("overview"),
                "air_date": s.get("air_date") or tmdb_season_map.get(s["season_number"], {}).get("air_date"),
            }
            for s in base_seasons_meta
        ]

        where_to_watch = await get_where_to_watch(
            db, effective_user_id, series_tmdb_id, MediaType.series, show=show, tmdb_key=api_key
        )

        # Overlay episode translations for the seasons dict
        if metadata_lang:
            all_ep_ids = [ep["id"] for ep_list in seasons.values() for ep in ep_list if ep.get("id")]
            if all_ep_ids:
                ep_trans = await get_media_translations(db, all_ep_ids, metadata_lang)
                for ep_list in seasons.values():
                    apply_media_translations(ep_list, ep_trans)

        rewatch_info = None
        if active_rewatch:
            progress_ids = await get_rewatch_progress_media_ids(db, active_rewatch.id)
            rewatch_info = {
                "started_at": active_rewatch.started_at.isoformat(),
                "watched": len(progress_ids),
                "total": total_aired_episodes(show),
            }

        show_watch_stats = await get_watch_stats(db, effective_user_id, show_id=show.id)

        show_dict = format_show(show)
        if metadata_lang and tmdb_extra:
            for field, tmdb_key in [("title", "name"), ("overview", "overview"), ("tagline", "tagline")]:
                val = tmdb_extra.get(tmdb_key)
                if val:
                    show_dict[field] = val
            # Use the language-specific poster when TMDB has one - its
            # get_show(language=...) already returns the localized poster if it
            # exists, or the default otherwise, so this only changes anything
            # when a translated poster is actually available (#235 follow-up).
            tmdb_poster = tmdb_extra.get("poster_path")
            if tmdb_poster:
                show_dict["poster_path"] = tmdb.poster_url(tmdb_poster)

        show_payload = {
            **show_dict,
            "episode_order": selected_episode_order,
            "episode_order_label": selected_order_label,
            "tvdb_id": (
                (order_preference.tvdb_id if order_preference else None)
                or show.tvdb_id
                or (tmdb_extra or show.tmdb_data or {}).get("external_ids", {}).get("tvdb_id")
            ),
            "seasons_meta": enhanced_seasons_meta,
            "original_language": (show.tmdb_data or {}).get("original_language") or (tmdb_extra or {}).get("original_language"),
            "age_rating": _extract_show_content_rating(tmdb_extra) if tmdb_extra else None,
            "imdb_id": (tmdb_extra or show.tmdb_data or {}).get("external_ids", {}).get("imdb_id"),
            "adult": (tmdb_extra or show.tmdb_data or {}).get("adult", False),
            "in_library": state_item.get("collection_pct", 0) > 0 if state_item else False,
            "watched": state_item.get("watched", False) if state_item else False,
            "rewatch": rewatch_info,
            "dropped": show.id in dropped_show_ids,
            "in_lists": state_item.get("in_lists", []),
            "collection_pct": state_item.get("collection_pct", 0),
            "watch_pct": state_item.get("watch_pct", 0),
            "watch_started": state_item.get("watch_started", False),
            "is_monitored": state_item.get("is_monitored", False),
            "request_enabled": state_item.get("request_enabled", False),
            "request_status": state_item.get("request_status"),
            "user_rating": state_item.get("user_rating"),
            "play_count": show_watch_stats.plays,
            "watch_time_minutes": show_watch_stats.watch_time_minutes,
            "last_watched_at": show_watch_stats.last_watched_at,
            "season_states": season_states,
            "seasons": {f"season_{k}": v for k, v in sorted(seasons.items())},
            "created_by": [
                {"tmdb_id": c["id"], "name": c["name"]}
                for c in (tmdb_extra or show.tmdb_data or {}).get("created_by", [])
            ],
            "cast": cast,
            "crew": crew,
            "networks": networks,
            "where_to_watch": where_to_watch,
        }
        if order_positions_by_canonical:
            season_art = await _tvdb_season_art(
                db, effective_user_id, selected_episode_order, show_payload.get("tvdb_id"),
            )
            _remap_show_seasons(show_payload, order_positions_by_canonical, season_art)
        return show_payload

    # 2. If not local, fetch from TMDB - pass the viewer's metadata language so
    # list-only / non-library shows are translated too (in-library shows use the
    # stored ShowTranslation instead; see the `if show:` branch above). #235.
    api_key = await get_user_tmdb_key(db, effective_user_id)
    if not check_tmdb_key(api_key):
        raise HTTPException(
            status_code=404, detail="Show not found and TMDB key not configured"
        )

    metadata_lang = await get_user_metadata_language(db, effective_user_id)
    try:
        data = await tmdb.get_show(series_tmdb_id, api_key=api_key, language=metadata_lang)

        cast = [
            {
                "tmdb_id": c.get("id"),
                "name": c.get("name"),
                "character": c.get("character"),
                "profile_path": tmdb.poster_url(c.get("profile_path")),
            }
            for c in data.get("credits", {}).get("cast", [])[:12]
        ]

        crew = tmdb.notable_crew(data.get("credits", {}))

        networks = [
            {
                "id": n["id"],
                "name": n["name"],
                "logo_path": tmdb.poster_url(n.get("logo_path"), size="w500")
                if n.get("logo_path")
                else None,
                "origin_country": n.get("origin_country"),
            }
            for n in data.get("networks", [])
        ]

        state_item_tmdb: dict = {"tmdb_id": series_tmdb_id, "type": "series"}
        await enrich_with_state(db, effective_user_id, [state_item_tmdb])

        where_to_watch = await get_where_to_watch(
            db, effective_user_id, series_tmdb_id, MediaType.series, tmdb_key=api_key
        )

        # This branch has no local Show row, so none of the watched/collection
        # per-season stats above are available - but season list membership only
        # needs the show's Media row (independent of the local Show table), so it
        # can still be populated here rather than left as an empty season_states.
        season_list_membership: dict[int, list[int]] = {}
        show_media_q = await db.execute(
            select(Media).where(Media.tmdb_id == series_tmdb_id, Media.media_type == MediaType.series)
        )
        show_media = show_media_q.scalar_one_or_none()
        if show_media:
            user_lists_q = await db.execute(select(UserList.id).where(UserList.user_id == effective_user_id))
            user_list_ids = [r[0] for r in user_lists_q.all()]
            if user_list_ids:
                season_lists_q = await db.execute(
                    select(ListItem.season_number, ListItem.list_id).where(
                        ListItem.media_id == show_media.id,
                        ListItem.season_number.isnot(None),
                        ListItem.list_id.in_(user_list_ids),
                    )
                )
                for sn_, list_id in season_lists_q.all():
                    season_list_membership.setdefault(sn_, []).append(list_id)
        season_states_tmdb = {
            s["season_number"]: {
                "in_library": False,
                "collection_pct": 0,
                "watched": False,
                "watch_pct": 0,
                "watch_started": False,
                "user_rating": None,
                "in_lists": season_list_membership.get(s["season_number"], []),
            }
            for s in data.get("seasons", [])
        }

        tmdb_show_payload = {
            "id": None,
            "tmdb_id": series_tmdb_id,
            "episode_order": selected_episode_order,
            "episode_order_label": selected_order_label,
            "tvdb_id": (
                (order_preference.tvdb_id if order_preference else None)
                or data.get("external_ids", {}).get("tvdb_id")
            ),
            "title": data.get("name"),
            "original_title": data.get("original_name"),
            "overview": data.get("overview"),
            "poster_path": tmdb.poster_url(data.get("poster_path")),
            "backdrop_path": tmdb.poster_url(data.get("backdrop_path"), size="w1280"),
            "tmdb_rating": data.get("vote_average"),
            "status": data.get("status"),
            "tagline": data.get("tagline"),
            "first_air_date": data.get("first_air_date"),
            "last_air_date": data.get("last_air_date"),
            "genres": [g["name"] for g in data.get("genres", [])],
            "original_language": data.get("original_language"),
            "age_rating": _extract_show_content_rating(data),
            "imdb_id": data.get("external_ids", {}).get("imdb_id"),
            "adult": data.get("adult", False),
            "in_library": state_item_tmdb.get("collection_pct", 0) > 0,
            "watched": state_item_tmdb.get("watched", False),
            "in_lists": state_item_tmdb.get("in_lists", []),
            "collection_pct": state_item_tmdb.get("collection_pct", 0),
            "is_monitored": state_item_tmdb.get("is_monitored", False),
            "request_enabled": state_item_tmdb.get("request_enabled", False),
            "request_status": state_item_tmdb.get("request_status"),
            "user_rating": state_item_tmdb.get("user_rating"),
            "created_by": [
                {"tmdb_id": c["id"], "name": c["name"]}
                for c in data.get("created_by", [])
            ],
            "cast": cast,
            "crew": crew,
            "networks": networks,
            "seasons_meta": [
                {
                    "season_number": s["season_number"],
                    "poster_path": tmdb.poster_url(s.get("poster_path")),
                    "episode_count": s["episode_count"],
                    "name": s["name"],
                    "air_date": s.get("air_date"),
                    "overview": s.get("overview"),
                    "tmdb_rating": s.get("vote_average"),
                }
                for s in data.get("seasons", [])
            ],
            "seasons": {},
            "season_states": season_states_tmdb,
            "where_to_watch": where_to_watch,
        }
        if order_positions_by_canonical:
            season_art = await _tvdb_season_art(
                db, effective_user_id, selected_episode_order,
                (data.get("external_ids") or {}).get("tvdb_id"),
            )
            _remap_show_seasons(tmdb_show_payload, order_positions_by_canonical, season_art)
        return tmdb_show_payload
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"TMDB Show not found: {e}")


def apply_show_metadata(show: ShowModel, data: dict) -> None:
    """Writes TMDB show-detail fields onto a local Show row. Shared by the
    manual 'Refresh Metadata' action below, the daily metadata sweep
    (main.py's _show_metadata_refresher), and Next Up's on-demand self-heal
    (routers/history.py), so all keep exactly the same field mapping.

    Never call this with TMDB data for a show whose tmdb_data snapshot is
    TVDB-sourced (tmdb_data.source == "tvdb") - its season layout is
    TVDB-shaped (#335) and would be clobbered."""
    show.title = data.get("name") or show.title
    show.original_title = data.get("original_name")
    show.overview = data.get("overview")
    show.poster_path = tmdb.poster_url(data.get("poster_path"))
    show.backdrop_path = tmdb.poster_url(data.get("backdrop_path"), size="w1280")
    show.tmdb_rating = data.get("vote_average")
    show.status = data.get("status")
    show.tagline = data.get("tagline")
    show.first_air_date = data.get("first_air_date")
    show.last_air_date = data.get("last_air_date")
    show.tmdb_data = {
        "genres": [g["name"] for g in data.get("genres", [])],
        "external_ids": data.get("external_ids", {}),
        "original_language": data.get("original_language"),
        # Kept so capped_season_episode_counts() can exclude unaired episodes
        # from cache-only callers like Next Up, which have no tmdb_extra (#296).
        "last_episode_to_air": data.get("last_episode_to_air"),
        # Kept so Next Up's missing-episode fallback can tell from the DB alone
        # whether a new episode can have aired since this snapshot was written
        # (routers/history.py's _next_up_needs_live_fetch, #332).
        "next_episode_to_air": data.get("next_episode_to_air"),
        # When this snapshot was written - the daily metadata sweep and Next Up
        # use it to bound how stale the snapshot may get before re-fetching.
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "seasons": [
            {
                "season_number": s["season_number"],
                "poster_path": tmdb.poster_url(s.get("poster_path")),
                "episode_count": s["episode_count"],
                "name": s["name"],
                "air_date": s.get("air_date"),
                "overview": s.get("overview"),
            }
            for s in data.get("seasons", [])
        ],
        "networks": [
            {
                "id": n.get("id"),
                "name": n.get("name"),
                "logo_path": n.get("logo_path"),
                "origin_country": n.get("origin_country"),
            }
            for n in data.get("networks", [])
        ],
    }


# ── TVDB Show Endpoints ─────────────────────────────────────────────────────


