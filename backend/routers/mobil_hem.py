"""Scrob Mobil – Hem (fas 1). Fork-egen fil (grenen mobil i glenninja/scrob).

Ett samlat anrop för startfliken, så att sidan bara behöver en förfrågan:

- nyss_sett: betygskön (H1, R3), alltid överst. Filmer och hela säsonger som
  setts klart den senaste veckan och saknar betyg.
- nytt: Nytt sen sist. Det som släppts de senaste två veckorna av det som
  bevakas i Sonarr och Radarr, med status (jellyfin/laddas/saknas). Utan
  Sonarr/Radarr: nya avsnitt i Jellyfin av serier jag sett och filmer ur Att se.
- fortsatt: serier och påbörjade filmer som setts de senaste två veckorna.
- redo: det i Att se som finns i Jellyfin.
- kommer: kommande avsnitt den närmaste veckan, ur Scrobs kalendercache.
- ordning: delarna ovan (utom nyss_sett) med flest nya saker sedan förra
  besöket först. sen_sist är förra besöket; det sparas i preferences.

Överhoppade titlar sparas i user_settings.preferences["mobil"]["betyg_hoppa"],
så att inga egna migrationer behövs. Själva betyget sätts med POST /ratings.
"""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from core.mobil_kallor import procent
from core.native_watchlist import get_watchlist
from core.rewatch import capped_season_episode_counts
from core.timeutil import utcnow
from core.translations import get_media_translations, get_show_translations, get_user_metadata_language
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.events import WatchEvent
from models.collection import Collection
from models.lists import ListItem
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User, UserSettings

router = APIRouter()

NYSS_SETT_DAGAR = 7
MAX_HOPPADE = 500
MAX_ATT_SE = 40
AKTIV_DAGAR = 14      # Fortsätt: sett något de senaste två veckorna
NYTT_DAGAR = 14       # Nytt sen sist: släppt de senaste två veckorna
KOMMER_DAGAR = 7      # Kommer snart: den närmaste veckan
SESSION_MINUTER = 30  # besök inom en halvtimme räknas som samma besök


# ── Ren logik (testas i tests/test_mobil_hem.py) ──────────────────────────────

def nyckel_film(media_id: int) -> str:
    return f"film:{media_id}"


def nyckel_sasong(show_id: int, sasong: int) -> str:
    return f"sasong:{show_id}:{sasong}"


def sasong_fardigsand(show, sasong: int, idag: date | None = None) -> int:
    """Antal avsnitt i säsongen om hela säsongen har sänts, annars 0.

    Jämför TMDB:s fulla antal med antalet som sänts hittills. En säsong som
    fortfarande pågår (eller saknar metadata) ger 0 och hamnar inte i kön.
    """
    if sasong == 0:
        return 0
    fullt = {
        s.get("season_number"): s.get("episode_count") or 0
        for s in (show.tmdb_data or {}).get("seasons", [])
    }.get(sasong, 0)
    if fullt <= 0:
        return 0
    sant = capped_season_episode_counts(show, today=idag).get(sasong, 0)
    return fullt if sant >= fullt else 0


def sasong_klar(sedda_avsnitt: set[int], antal: int) -> bool:
    """Alla avsnitt 1..antal är sedda (minst en gång, när som helst)."""
    return antal > 0 and all(n in sedda_avsnitt for n in range(1, antal + 1))


def sortera_ko(poster: list[dict], hoppade: set[str]) -> list[dict]:
    """Ta bort överhoppade och sortera med det senast sedda först."""
    return sorted(
        (p for p in poster if p["nyckel"] not in hoppade),
        key=lambda p: p["sett"],
        reverse=True,
    )


def kommande(poster: list[dict], idag: date, max_antal: int = 10) -> list[dict]:
    """H5: första kommande avsnittet per serie, i datumordning."""
    per_serie: dict = {}
    for e in sorted(poster, key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0)):
        d = e.get("air_date")
        if not d or d < idag.isoformat():
            continue
        nyckel = e.get("show_id") or e.get("show_tmdb_id")
        if nyckel in per_serie:
            per_serie[nyckel]["antal"] += 1
            continue
        per_serie[nyckel] = {
            "tmdb_id": e.get("show_tmdb_id"), "tvdb_id": e.get("show_tvdb_id"), "titel": e.get("show_title") or "",
            "affisch": e.get("poster_path"), "datum": d, "sasong": e.get("season_number"),
            "avsnitt": e.get("episode_number"), "premiar": e.get("episode_number") == 1, "antal": 1,
        }
    return list(per_serie.values())[:max_antal]


def tolka_tid(varde) -> datetime | None:
    """ISO-tid (med eller utan Z/offset) eller datetime → naiv UTC."""
    if isinstance(varde, datetime):
        d = varde
    elif isinstance(varde, str) and varde:
        try:
            d = datetime.fromisoformat(varde.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(timezone.utc).replace(tzinfo=None)
    return d


def sen_sist(mobil: dict, nu: datetime) -> tuple[datetime | None, dict]:
    """När Hem senast öppnades, sett från det här besöket.

    Ett besök som kommer inom SESSION_MINUTER från förra räknas till samma
    session, så att Nytt-prickarna inte försvinner när man går in på en titel
    och tillbaka. Returnerar (jämförelsetid, nya värden att spara).
    """
    forra = tolka_tid(mobil.get("hem_forra"))
    senast = tolka_tid(mobil.get("hem_senast"))
    if senast and nu - senast < timedelta(minutes=SESSION_MINUTER):
        jamfor = forra
    else:
        jamfor = senast
    return jamfor, {"hem_forra": jamfor.isoformat() if jamfor else None, "hem_senast": nu.isoformat()}


def aktiva(next_up: list[dict], nu: datetime, dagar: int = AKTIV_DAGAR) -> list[dict]:
    """Serier där något setts de senaste `dagar` dagarna."""
    grans = nu - timedelta(days=dagar)
    return [p for p in next_up if (t := tolka_tid(p.get("last_watched_at"))) and t >= grans]


def _poster_url(bilder: list[dict] | None) -> str | None:
    for b in bilder or []:
        if b.get("coverType") == "poster":
            return b.get("remoteUrl") or b.get("url")
    return None


def _ar_ny(tid: datetime | None, jamfor: datetime | None) -> bool:
    # Första besöket (ingen jämförelsetid) märker ingenting som nytt.
    return bool(tid and jamfor and tid > jamfor)


def _i_ko(laddas, id_) -> tuple[float, float] | None:
    """(storlek, kvar) ur kön. laddas är en dict från mobil_kallor.ko, eller en
    mängd id:n när storleken inte är känd."""
    if isinstance(laddas, dict):
        return laddas.get(id_)
    return (0.0, 0.0) if id_ in laddas else None


def nytt_fran_sonarr(avsnitt: list[dict], laddas, sedda: set[tuple], jamfor: datetime | None) -> list[dict]:
    """Sända avsnitt av bevakade serier, ihopslagna per serie.

    sedda innehåller ("tmdb", id, säsong, avsnitt) och ("tvdb", id, säsong, avsnitt).
    """
    per_serie: dict = {}
    for e in sorted(avsnitt, key=lambda e: (e.get("seasonNumber") or 0, e.get("episodeNumber") or 0)):
        s, a = e.get("seasonNumber"), e.get("episodeNumber")
        serie = e.get("series") or {}
        tmdb, tvdb = serie.get("tmdbId") or None, serie.get("tvdbId") or None
        if not s or a is None or not (tmdb or tvdb) or not e.get("monitored", True):
            continue
        if ("tmdb", tmdb, s, a) in sedda or ("tvdb", tvdb, s, a) in sedda:
            continue
        tid = tolka_tid(e.get("airDateUtc"))
        nyckel = tmdb or f"tvdb{tvdb}"
        kort = per_serie.get(nyckel)
        if kort is None:
            kort = per_serie[nyckel] = {
                "typ": "serie", "tmdb_id": tmdb, "tvdb_id": tvdb, "titel": serie.get("title") or "",
                "affisch": _poster_url(serie.get("images")), "sasong": s, "avsnitt": a, "antal": 0,
                "tid": tid, "ny": False, "_fil": False, "_laddas": False, "_storlek": 0.0, "_kvar": 0.0,
            }
        kort["antal"] += 1
        if tid and (kort["tid"] is None or tid > kort["tid"]):
            kort["tid"] = tid
        kort["ny"] = kort["ny"] or _ar_ny(tid, jamfor)
        kort["_fil"] = kort["_fil"] or bool(e.get("hasFile"))
        ko = _i_ko(laddas, e.get("id"))
        if ko is not None:
            kort["_laddas"] = True
            kort["_storlek"] += ko[0]
            kort["_kvar"] += ko[1]
    ut = []
    for k in per_serie.values():
        fil, laddar, storlek, kvar = k.pop("_fil"), k.pop("_laddas"), k.pop("_storlek"), k.pop("_kvar")
        k["status"] = "jellyfin" if fil else ("laddas" if laddar else "saknas")
        k["procent"] = procent(storlek, kvar) if k["status"] == "laddas" else None
        k["text"] = f"{k['antal']} nya avsnitt" if k["antal"] > 1 else f"Säsong {k['sasong']}, avsnitt {k['avsnitt']}"
        ut.append(k)
    return ut


def nytt_fran_radarr(
    filmer: list[dict], laddas, sedda: set[int], jamfor: datetime | None, start: datetime, nu: datetime,
) -> list[dict]:
    """Bevakade filmer som släppts digitalt eller på skiva mellan start och nu."""
    ut = []
    for f in filmer:
        tmdb = f.get("tmdbId")
        if not tmdb or tmdb in sedda or not f.get("monitored", True):
            continue
        datum = [t for t in (tolka_tid(f.get("digitalRelease")), tolka_tid(f.get("physicalRelease"))) if t and start <= t <= nu]
        if not datum:
            continue
        tid = min(datum)
        ko = _i_ko(laddas, f.get("id"))
        status = "jellyfin" if f.get("hasFile") else ("laddas" if ko is not None else "saknas")
        ut.append({
            "typ": "film", "tmdb_id": tmdb, "tvdb_id": None, "titel": f.get("title") or "",
            "affisch": _poster_url(f.get("images")), "tid": tid, "ny": _ar_ny(tid, jamfor), "status": status,
            "procent": procent(*ko) if status == "laddas" and ko else None,
            "text": f"Film från {f['year']}" if f.get("year") else "Film",
        })
    return ut


def ordna_nytt(kort: list[dict], max_antal: int = 12) -> list[dict]:
    """Senast släppt först; tiden skickas som ISO-text."""
    kort = sorted(kort, key=lambda k: k.get("tid") or datetime.min, reverse=True)[:max_antal]
    for k in kort:
        t = k.pop("tid", None)
        k["datum"] = t.isoformat() if isinstance(t, datetime) else t
    return kort


def film_fortsatt(poster: list[dict], nu: datetime, dagar: int = AKTIV_DAGAR) -> list[dict]:
    """Jellyfins påbörjade filmer → {tmdb_id, procent, kvar_min, senast}."""
    from core.jellyfin import get_jellyfin_tmdb_id

    grans = nu - timedelta(days=dagar)
    ut = []
    for p in poster:
        tmdb = get_jellyfin_tmdb_id(p.get("ProviderIds") or {})
        data = p.get("UserData") or {}
        senast = tolka_tid(data.get("LastPlayedDate"))
        langd, pos = p.get("RunTimeTicks") or 0, data.get("PlaybackPositionTicks") or 0
        if not tmdb or not senast or senast < grans or langd <= 0:
            continue
        ut.append({
            "tmdb_id": tmdb, "titel": p.get("Name") or "", "procent": min(1.0, pos / langd),
            "kvar_min": max(1, round((langd - pos) / 600_000_000)), "senast": senast,
        })
    return ut


DELAR = ("nytt", "fortsatt", "redo", "kommer")


def smart_ordning(nya: dict[str, int]) -> list[str]:
    """Delen med flest nya saker sedan sist först; vid lika gäller DELAR."""
    return sorted(DELAR, key=lambda d: (-nya.get(d, 0), DELAR.index(d)))


def _ar(datum: str | None) -> int | None:
    return int(datum[:4]) if datum and datum[:4].isdigit() else None


def _sasongsdata(show, sasong: int) -> dict:
    for s in (show.tmdb_data or {}).get("seasons", []):
        if s.get("season_number") == sasong:
            return s
    return {}


# ── Inställningar ─────────────────────────────────────────────────────────────

async def _settings(db: AsyncSession, user_id: int) -> UserSettings | None:
    return (await db.execute(
        select(UserSettings).where(UserSettings.user_id == user_id)
    )).scalar_one_or_none()


def _hoppade(settings: UserSettings | None) -> list[str]:
    prefs = (settings.preferences or {}) if settings else {}
    return list((prefs.get("mobil") or {}).get("betyg_hoppa") or [])


def _spara_hoppade(settings: UserSettings, lista: list[str]) -> None:
    prefs = dict(settings.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    mobil["betyg_hoppa"] = lista[-MAX_HOPPADE:]
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")


# ── Nyss sett ────────────────────────────────────────────────────────────────

async def _nyss_sett(db: AsyncSession, user_id: int, hoppade: set[str], lang: str | None) -> list[dict]:
    sedan = utcnow() - timedelta(days=NYSS_SETT_DAGAR)
    poster: list[dict] = []

    # Filmer
    film_rader = (await db.execute(
        select(Media, func.max(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= sedan,
            Media.media_type == MediaType.movie,
        )
        .group_by(Media.id)
    )).all()
    if film_rader:
        ids = [m.id for m, _ in film_rader]
        betygsatta = set((await db.execute(
            select(Rating.media_id).where(
                Rating.user_id == user_id,
                Rating.media_id.in_(ids),
                Rating.season_number.is_(None),
            )
        )).scalars().all())
        oversatt = await get_media_translations(db, ids, lang) if lang else {}
        for m, sett in film_rader:
            if m.id in betygsatta:
                continue
            t = oversatt.get(m.id) or {}
            poster.append({
                "nyckel": nyckel_film(m.id),
                "typ": "film",
                "titel": t.get("title") or m.title,
                "ar": _ar(m.release_date),
                "sasong": None,
                "antal_avsnitt": None,
                "affisch": t.get("poster_path") or m.poster_path,
                "bakgrund": m.backdrop_path,
                "sett": sett.isoformat(),
                "betyg_for": {"media_type": "movie", "media_id": m.id, "tmdb_id": m.tmdb_id},
            })

    # Säsonger: (serie, säsong) där något avsnitt setts klart i fönstret.
    kandidater = (await db.execute(
        select(Media.show_id, Media.season_number, func.max(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == user_id,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= sedan,
            Media.media_type == MediaType.episode,
            Media.show_id.isnot(None),
            Media.season_number > 0,
        )
        .group_by(Media.show_id, Media.season_number)
    )).all()
    if kandidater:
        show_ids = list({k[0] for k in kandidater})
        shows = {s.id: s for s in (await db.execute(select(Show).where(Show.id.in_(show_ids)))).scalars().all()}

        sedda: dict[tuple[int, int], set[int]] = {}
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
                sedda.setdefault((show_id, sn), set()).add(en)

        # Säsongsbetyg sitter på seriens Media-rad (media_type series).
        tmdb_ids = [s.tmdb_id for s in shows.values() if s.tmdb_id]
        tvdb_ids = [s.tvdb_id for s in shows.values() if s.tvdb_id and not s.tmdb_id]
        serie_villkor = []
        if tmdb_ids:
            serie_villkor.append(Media.tmdb_id.in_(tmdb_ids))
        if tvdb_ids:
            serie_villkor.append(Media.tvdb_id.in_(tvdb_ids))
        betygsatta_sasonger: set[tuple[str, int, int]] = set()
        if serie_villkor:
            for tmdb_id, tvdb_id, sn in (await db.execute(
                select(Media.tmdb_id, Media.tvdb_id, Rating.season_number)
                .join(Rating, Rating.media_id == Media.id)
                .where(
                    Rating.user_id == user_id,
                    Media.media_type == MediaType.series,
                    Rating.season_number.isnot(None),
                    Rating.episode_order.is_(None),
                    or_(*serie_villkor),
                )
            )).all():
                if tmdb_id:
                    betygsatta_sasonger.add(("tmdb", tmdb_id, sn))
                if tvdb_id:
                    betygsatta_sasonger.add(("tvdb", tvdb_id, sn))

        oversatt = await get_show_translations(db, show_ids, lang) if lang else {}
        for show_id, sn, sett in kandidater:
            show = shows.get(show_id)
            if not show:
                continue
            antal = sasong_fardigsand(show, sn)
            if not sasong_klar(sedda.get((show_id, sn), set()), antal):
                continue
            id_nyckel = ("tmdb", show.tmdb_id, sn) if show.tmdb_id else ("tvdb", show.tvdb_id, sn)
            if id_nyckel in betygsatta_sasonger:
                continue
            sd = _sasongsdata(show, sn)
            t = oversatt.get(show_id) or {}
            poster.append({
                "nyckel": nyckel_sasong(show_id, sn),
                "typ": "sasong",
                "titel": t.get("title") or show.title,
                "ar": _ar(sd.get("air_date")) or _ar(show.first_air_date),
                "sasong": sn,
                "antal_avsnitt": antal,
                "affisch": sd.get("poster_path") or t.get("poster_path") or show.poster_path,
                "bakgrund": show.backdrop_path,
                "sett": sett.isoformat(),
                "betyg_for": {
                    "media_type": "series",
                    "tmdb_id": show.tmdb_id,
                    "tvdb_id": None if show.tmdb_id else show.tvdb_id,
                    "season_number": sn,
                },
            })

    return sortera_ko(poster, hoppade)


# ── Fortsätt ─────────────────────────────────────────────────────────────────

async def _fortsatt_serier(db: AsyncSession, user: User, nu: datetime) -> list[dict]:
    # Upstreams Next Up, anropad direkt så att dold/släppt/osänt hanteras där.
    from routers.history import get_next_up

    data = await get_next_up(db=db, current_user=user, limit=None, include_hidden=False)
    poster = aktiva(data.get("next_up", []), nu)
    show_ids = list({p["show_id"] for p in poster if p.get("show_id")})
    shows = {}
    if show_ids:
        shows = {s.id: s for s in (await db.execute(select(Show).where(Show.id.in_(show_ids)))).scalars().all()}
    ut = []
    for p in poster:
        show = shows.get(p.get("show_id"))
        sd = _sasongsdata(show, p.get("season_number")) if show else {}
        ut.append({
            "typ": "serie",
            "show_id": p.get("show_id"),
            "show_tmdb_id": p.get("show_tmdb_id"),
            "tmdb_id": p.get("show_tmdb_id"),
            "titel": p.get("show_title") or p.get("title"),
            "avsnitt_titel": p.get("title"),
            "sasong": p.get("season_number"),
            "avsnitt": p.get("episode_number"),
            "antal_i_sasong": sd.get("episode_count"),
            "avsnitt_kvar": p.get("episodes_left"),
            "affisch": p.get("show_poster_path"),
            "bild": p.get("poster_path") or p.get("show_backdrop_path"),
            "bakgrund": (show.backdrop_path if show else None) or p.get("show_backdrop_path"),
            "sands": p.get("release_date"),
            "senast": tolka_tid(p.get("last_watched_at")),
        })
    return ut


def _las_konfig(*kandidater, url: str, token: str):
    """(url, token) från första inställningen som har båda, annars None.
    Till skillnad från upstreams _effective_* krävs inte rotmapp och kvalitet,
    eftersom Hem bara läser."""
    for k in kandidater:
        if k is not None and getattr(k, url, None) and getattr(k, token, None):
            return getattr(k, url), getattr(k, token)
    return None


async def _fortsatt_filmer(db: AsyncSession, user: User, nu: datetime, lang: str | None) -> list[dict]:
    """Påbörjade filmer: Jellyfins Fortsätt titta, och Scrobs egna punkter
    (från webhooks) för filmer Jellyfin inte känner till."""
    from core import mobil_kallor
    from models.connections import MediaServerConnection
    from models.playback_progress import PlaybackProgress

    filmer: dict[int, dict] = {}
    conn = (await db.execute(
        select(MediaServerConnection)
        .where(MediaServerConnection.user_id == user.id, MediaServerConnection.type == "jellyfin")
        .limit(1)
    )).scalar_one_or_none()
    if conn and conn.url and conn.token and conn.server_user_id:
        for f in film_fortsatt(await mobil_kallor.jellyfin_paborjade(conn.url, conn.token, conn.server_user_id) or [], nu):
            filmer[f["tmdb_id"]] = f

    for p, m in (await db.execute(
        select(PlaybackProgress, Media).join(Media, Media.id == PlaybackProgress.media_id)
        .where(
            PlaybackProgress.user_id == user.id,
            Media.media_type == MediaType.movie,
            PlaybackProgress.updated_at >= nu - timedelta(days=AKTIV_DAGAR),
        )
    )).all():
        if m.tmdb_id and m.tmdb_id not in filmer:
            kvar = round((m.runtime or 0) * (1 - (p.progress_percent or 0)))
            filmer[m.tmdb_id] = {"tmdb_id": m.tmdb_id, "titel": m.title, "procent": p.progress_percent or 0,
                                 "kvar_min": kvar or None, "senast": p.updated_at}
    if not filmer:
        return []

    media = {m.tmdb_id: m for m in (await db.execute(
        select(Media).where(Media.media_type == MediaType.movie, Media.tmdb_id.in_(list(filmer)))
    )).scalars().all()}
    oversatt = await get_media_translations(db, [m.id for m in media.values()], lang) if lang and media else {}
    ut = []
    for tmdb, f in filmer.items():
        m = media.get(tmdb)
        t = (oversatt.get(m.id) or {}) if m else {}
        ut.append({
            "typ": "film", "tmdb_id": tmdb,
            "titel": t.get("title") or (m.title if m else f["titel"]),
            "affisch": t.get("poster_path") or (m.poster_path if m else None),
            "bakgrund": m.backdrop_path if m else None,
            "procent": round(f["procent"], 3), "kvar_min": f["kvar_min"], "senast": f["senast"],
        })
    return ut


async def _fortsatt(db: AsyncSession, user: User, nu: datetime, lang: str | None) -> list[dict]:
    rader = await _fortsatt_serier(db, user, nu) + await _fortsatt_filmer(db, user, nu, lang)
    rader.sort(key=lambda r: r.get("senast") or datetime.min, reverse=True)
    for r in rader:
        r["senast"] = r["senast"].isoformat() if r.get("senast") else None
    return rader


# ── Nytt sen sist ────────────────────────────────────────────────────────────

async def _sedda_avsnitt(db: AsyncSession, uid: int, tmdbs: set[int], tvdbs: set[int]) -> set[tuple]:
    if not tmdbs and not tvdbs:
        return set()
    rader = (await db.execute(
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
    sedda: set[tuple] = set()
    for tmdb, tvdb, s, a in rader:
        if tmdb:
            sedda.add(("tmdb", tmdb, s, a))
        if tvdb:
            sedda.add(("tvdb", tvdb, s, a))
    return sedda


async def _sedda_filmer(db: AsyncSession, uid: int, tmdbs: set[int]) -> set[int]:
    if not tmdbs:
        return set()
    return set((await db.execute(
        select(Media.tmdb_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
            Media.media_type == MediaType.movie, Media.tmdb_id.in_(tmdbs),
        )
    )).scalars().all())


async def _nytt_jellyfin(
    db: AsyncSession, uid: int, start: datetime, jamfor: datetime | None, serier: bool, filmer: bool,
) -> list[dict]:
    """Reserv utan Sonarr/Radarr: nya avsnitt i Jellyfin av serier jag sett,
    och filmer ur Att se som kommit in i Jellyfin."""
    rader = (await db.execute(
        select(Media, Show, func.max(Collection.added_at))
        .join(Collection, Collection.media_id == Media.id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(Collection.user_id == uid, Collection.added_at >= start)
        .group_by(Media.id, Show.id)
    )).all()
    if not rader:
        return []
    ids = [m.id for m, _, _ in rader]
    sedda = set((await db.execute(
        select(WatchEvent.media_id).where(
            WatchEvent.user_id == uid, WatchEvent.completed == True, WatchEvent.media_id.in_(ids),  # noqa: E712
        )
    )).scalars().all())
    show_ids = {s.id for _, s, _ in rader if s is not None}
    foljda = set((await db.execute(
        select(Media.show_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, Media.show_id.in_(show_ids or {0}))
        .distinct()
    )).scalars().all())
    lista = await get_watchlist(db, uid)
    att_se = set()
    if lista is not None:
        att_se = set((await db.execute(
            select(ListItem.media_id).where(ListItem.list_id == lista.id)
        )).scalars().all())

    per_serie: dict[int, dict] = {}
    ut: list[dict] = []
    for m, show, tillagd in sorted(rader, key=lambda r: (r[0].season_number or 0, r[0].episode_number or 0)):
        if m.id in sedda:
            continue
        if m.media_type == MediaType.episode and serier and show is not None and show.id in foljda:
            k = per_serie.get(show.id)
            if k is None:
                k = per_serie[show.id] = {
                    "typ": "serie", "tmdb_id": show.tmdb_id, "tvdb_id": show.tvdb_id, "titel": show.title,
                    "affisch": show.poster_path, "sasong": m.season_number, "avsnitt": m.episode_number,
                    "antal": 0, "tid": None, "ny": False, "status": "jellyfin",
                }
                ut.append(k)
            k["antal"] += 1
            k["tid"] = max(filter(None, (k["tid"], tillagd)))
            k["ny"] = k["ny"] or _ar_ny(tillagd, jamfor)
        elif m.media_type == MediaType.movie and filmer and m.id in att_se and m.tmdb_id:
            ut.append({
                "typ": "film", "tmdb_id": m.tmdb_id, "tvdb_id": None, "titel": m.title, "affisch": m.poster_path,
                "tid": tillagd, "ny": _ar_ny(tillagd, jamfor), "status": "jellyfin",
                "text": f"Film från {_ar(m.release_date)}" if _ar(m.release_date) else "Film",
            })
    for k in per_serie.values():
        k["text"] = f"{k['antal']} nya avsnitt" if k["antal"] > 1 else f"Säsong {k['sasong']}, avsnitt {k['avsnitt']}"
    return ut


async def _nytt(db: AsyncSession, user: User, settings: UserSettings | None, nu: datetime, jamfor: datetime | None) -> tuple[list[dict], dict]:
    import asyncio

    from core import mobil_kallor
    from routers.media import _get_global_settings

    gs = await _get_global_settings(db)
    sonarr = _las_konfig(settings, gs, url="sonarr_url", token="sonarr_token")
    radarr = _las_konfig(settings, gs, url="radarr_url", token="radarr_token")
    start = nu - timedelta(days=NYTT_DAGAR)
    kort: list[dict] = []
    kallor = {"sonarr": False, "radarr": False}

    s_svar, r_svar = await asyncio.gather(
        asyncio.gather(mobil_kallor.sonarr_slappt(*sonarr, start, nu), mobil_kallor.ko(*sonarr, "episodeId")) if sonarr else _inget(),
        asyncio.gather(mobil_kallor.radarr_slappt(*radarr, start, nu), mobil_kallor.ko(*radarr, "movieId")) if radarr else _inget(),
    )
    if s_svar and s_svar[0] is not None:
        avsnitt, laddas = s_svar
        tmdbs = {(e.get("series") or {}).get("tmdbId") for e in avsnitt} - {None, 0}
        tvdbs = {(e.get("series") or {}).get("tvdbId") for e in avsnitt} - {None, 0}
        kort += nytt_fran_sonarr(avsnitt, laddas, await _sedda_avsnitt(db, user.id, tmdbs, tvdbs), jamfor)
        kallor["sonarr"] = True
    if r_svar and r_svar[0] is not None:
        filmer, laddas = r_svar
        tmdbs = {f.get("tmdbId") for f in filmer} - {None, 0}
        kort += nytt_fran_radarr(filmer, laddas, await _sedda_filmer(db, user.id, tmdbs), jamfor, start, nu)
        kallor["radarr"] = True
    if not (kallor["sonarr"] and kallor["radarr"]):
        kort += await _nytt_jellyfin(db, user.id, start, jamfor, serier=not kallor["sonarr"], filmer=not kallor["radarr"])

    # Scrobs egna affischer (och svenska titlar för filmer) i första hand.
    serie_tmdb = {k["tmdb_id"] for k in kort if k["typ"] == "serie" and k["tmdb_id"]}
    film_tmdb = {k["tmdb_id"] for k in kort if k["typ"] == "film"}
    shows = {s.tmdb_id: s for s in (await db.execute(select(Show).where(Show.tmdb_id.in_(serie_tmdb or {0})))).scalars().all()}
    filmer_db = {m.tmdb_id: m for m in (await db.execute(
        select(Media).where(Media.media_type == MediaType.movie, Media.tmdb_id.in_(film_tmdb or {0}))
    )).scalars().all()}
    for k in kort:
        rad = shows.get(k["tmdb_id"]) if k["typ"] == "serie" else filmer_db.get(k["tmdb_id"])
        if rad is not None and rad.poster_path:
            k["affisch"] = rad.poster_path
    return ordna_nytt(kort), kallor


async def _inget():
    return None


# ── Redo att se ──────────────────────────────────────────────────────────────

async def _redo(db: AsyncSession, uid: int, lang: str | None, jamfor: datetime | None) -> list[dict]:
    """Det i Att se som finns i Jellyfin, senast inkommet först."""
    lista = await get_watchlist(db, uid)
    if lista is None:
        return []
    rader = (await db.execute(
        select(ListItem).options(selectinload(ListItem.media))
        .where(ListItem.list_id == lista.id, ListItem.season_number.is_(None))
    )).scalars().all()
    filmer = {r.media.id: r for r in rader if r.media.media_type == MediaType.movie}
    serier = {r.media.tmdb_id: r for r in rader if r.media.media_type != MediaType.movie and r.media.tmdb_id}
    inkom: dict[int, datetime] = {}  # list_item_id → när den kom in i Jellyfin
    if filmer:
        for mid, t in (await db.execute(
            select(Collection.media_id, func.max(Collection.added_at))
            .where(Collection.user_id == uid, Collection.media_id.in_(list(filmer)))
            .group_by(Collection.media_id)
        )).all():
            inkom[filmer[mid].id] = t
        for mid in (await db.execute(
            select(WatchEvent.media_id).where(
                WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
                WatchEvent.media_id.in_(list(filmer)),
            )
        )).scalars().all():
            inkom.pop(filmer[mid].id, None)
    if serier:
        for tmdb, t in (await db.execute(
            select(Show.tmdb_id, func.max(Collection.added_at))
            .select_from(Collection)
            .join(Media, Media.id == Collection.media_id)
            .join(Show, Show.id == Media.show_id)
            .where(Collection.user_id == uid, Show.tmdb_id.in_(list(serier)))
            .group_by(Show.tmdb_id)
        )).all():
            inkom[serier[tmdb].id] = t
    valda = sorted((r for r in rader if r.id in inkom), key=lambda r: inkom[r.id] or datetime.min, reverse=True)
    oversatt = await get_media_translations(db, [r.media_id for r in valda], lang) if lang and valda else {}
    ut = []
    for r in valda[:MAX_ATT_SE]:
        m = r.media
        t = oversatt.get(m.id) or {}
        ut.append({
            "list_item_id": r.id, "media_id": m.id,
            "typ": "film" if m.media_type == MediaType.movie else "serie",
            "tmdb_id": m.tmdb_id, "tvdb_id": m.tvdb_id,
            "titel": t.get("title") or m.title, "ar": _ar(m.release_date),
            "affisch": t.get("poster_path") or m.poster_path,
            "ny": _ar_ny(inkom[r.id], jamfor),
        })
    return ut


# ── Kommer snart ─────────────────────────────────────────────────────────────

async def _kommer(db: AsyncSession, user: User, idag: date) -> list[dict]:
    from routers.calendar import get_calendar
    try:
        svar = await get_calendar(cached_only=True, sonarr_only=False, sonarr_monitored=False, days=KOMMER_DAGAR + 1, db=db, current_user=user)
    except Exception:
        return []
    slut = (idag + timedelta(days=KOMMER_DAGAR)).isoformat()
    poster = [e for e in (svar.get("calendar") or {}).get("entries", []) if (e.get("air_date") or "9") <= slut]
    return kommande(poster, idag)


# ── Endpoints ────────────────────────────────────────────────────────────────

def _sla_ihop(fortsatt: list[dict], nytt: list[dict], redo: list[dict]) -> tuple[list[dict], list[dict]]:
    """Samma titel ska bara synas en gång. En serie i Fortsätt tar över sitt
    Nytt-kort (raden får dess prick och status); det som finns i Fortsätt
    eller Nytt tas bort ur Redo att se."""
    i_fortsatt = {(f["typ"], f["tmdb_id"]) for f in fortsatt}
    for f in fortsatt:
        for n in nytt:
            if f["typ"] == "serie" and n["typ"] == "serie" and n["tmdb_id"] and n["tmdb_id"] == f["tmdb_id"]:
                f["ny"] = n["ny"]
                f["status"] = n["status"]
                f["ladd_procent"] = n.get("procent")
    nytt = [n for n in nytt if (n["typ"], n["tmdb_id"]) not in i_fortsatt]
    upptagna = i_fortsatt | {(n["typ"], n["tmdb_id"]) for n in nytt}
    redo = [r for r in redo if (r["typ"], r["tmdb_id"]) not in upptagna]
    return nytt, redo


@router.get("/hem")
async def hem(
    bakgrund: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.mobil_attse import schemalagg
    schemalagg(bakgrund, current_user.id)
    # Utforska och dess trailers byggs i bakgrunden, så att de är klara när jag går dit.
    from routers.mobil_utforska import forvarm
    forvarm(current_user.id)
    nu = utcnow()
    idag = datetime.now(ZoneInfo("Europe/Stockholm")).date()
    settings = await _settings(db, current_user.id)
    lang = await get_user_metadata_language(db, current_user.id)

    mobil = ((settings.preferences or {}) if settings else {}).get("mobil") or {}
    jamfor, spara = sen_sist(mobil, nu)

    nyss = await _nyss_sett(db, current_user.id, set(_hoppade(settings)), lang)
    fortsatt = await _fortsatt(db, current_user, nu, lang)
    nytt, kallor = await _nytt(db, current_user, settings, nu, jamfor)
    redo = await _redo(db, current_user.id, lang, jamfor)
    kommer = await _kommer(db, current_user, idag)
    nytt, redo = _sla_ihop(fortsatt, nytt, redo)
    ordning = smart_ordning({
        "nytt": sum(1 for k in nytt if k["ny"]),
        "fortsatt": sum(1 for k in fortsatt if k.get("ny")),
        "redo": sum(1 for k in redo if k["ny"]),
    })

    if settings is not None:
        prefs = dict(settings.preferences or {})
        prefs["mobil"] = {**(prefs.get("mobil") or {}), **spara}
        settings.preferences = prefs
        flag_modified(settings, "preferences")
        await db.commit()

    return {
        "nyss_sett": nyss, "nytt": nytt, "fortsatt": fortsatt, "redo": redo, "kommer": kommer,
        "ordning": ordning, "sen_sist": jamfor.isoformat() if jamfor else None, "kallor": kallor,
    }


class HoppaIn(BaseModel):
    nyckel: str = Field(..., max_length=64, pattern=r"^(film:\d+|sasong:\d+:\d+)$")


@router.post("/betygsko/hoppa")
async def hoppa_over(
    body: HoppaIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Hoppa över en titel i betygskön. Går att ångra med DELETE."""
    settings = await _settings(db, current_user.id)
    if settings is None:
        settings = UserSettings(user_id=current_user.id)
        db.add(settings)
    lista = _hoppade(settings)
    if body.nyckel not in lista:
        lista.append(body.nyckel)
        _spara_hoppade(settings, lista)
        await db.commit()
    return {"status": "ok"}


@router.delete("/betygsko/hoppa")
async def angra_hoppa(
    nyckel: str = Query(..., max_length=64),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    if settings is not None:
        lista = _hoppade(settings)
        if nyckel in lista:
            lista.remove(nyckel)
            _spara_hoppade(settings, lista)
            await db.commit()
    return {"status": "ok"}


# ── Inställningar för mobilappen (S2) ────────────────────────────────────────

TEMAN = ("biograf", "streaming", "scrob")
KALLOR = ("imdb", "rt", "publik")


class InstallningarIn(BaseModel):
    tema: Optional[str] = Field(None, pattern=r"^(biograf|streaming|scrob)$")
    # Betygskällor som visas (IMDb, kritiker, publik). Tom lista = inga.
    kallor: Optional[list[str]] = None
    # För dig och Utvalt (mobil_fordig.rensa_val): genrer, år, typ och hur ofta listorna byts.
    fordig: Optional[dict] = None
    # Testläge för högen: 15 slumpade förslag vid varje besök.
    fordig_test: Optional[bool] = None
    # Hur högen styrs: svep och knappar, bara svep eller bara knappar.
    styrning: Optional[str] = Field(None, pattern=r"^(bada|svep|knappar)$")
    # Trailers: ljud på från början (valet följer sedan med mellan korten) och autostart i högen.
    trailer_ljud: Optional[bool] = None
    hog_autostart: Optional[bool] = None


def rensa_kallor(v) -> list[str]:
    """Bara kända källor, i fast ordning. Saknas valet visas alla."""
    if not isinstance(v, list):
        return list(KALLOR)
    return [k for k in KALLOR if k in v]


def styrning_for(mobil: dict) -> str:
    s = mobil.get("hog_styrning")
    return s if s in ("bada", "svep", "knappar") else "bada"


def _installningar_ut(mobil: dict) -> dict:
    tema = mobil.get("tema")
    from routers.mobil_fordig import GENRE_VAL, rensa_val
    return {
        "tema": tema if tema in TEMAN else "biograf",
        "kallor": rensa_kallor(mobil.get("kallor")),
        "fordig": rensa_val(mobil.get("fordig_val")),
        "fordig_test": bool(mobil.get("fordig_test")),
        "styrning": styrning_for(mobil),
        "trailer_ljud": bool(mobil.get("trailer_ljud")),
        "hog_autostart": bool(mobil.get("hog_autostart")),
        "genrer": [{"id": g, "namn": namn} for g, (namn, _) in GENRE_VAL.items()],
    }


@router.get("/installningar")
async def hamta_installningar(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    mobil = ((settings.preferences or {}) if settings else {}).get("mobil") or {}
    return _installningar_ut(mobil)


@router.post("/installningar")
async def spara_installningar(
    body: InstallningarIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    if settings is None:
        raise HTTPException(status_code=404, detail="Inställningar saknas")
    prefs = dict(settings.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    if body.tema is not None:
        mobil["tema"] = body.tema
    if body.kallor is not None:
        mobil["kallor"] = rensa_kallor(body.kallor)
    if body.fordig is not None:
        from routers.mobil_fordig import rensa_val
        mobil["fordig_val"] = rensa_val({**rensa_val(mobil.get("fordig_val")), **body.fordig})
    if body.styrning is not None:
        mobil["hog_styrning"] = body.styrning
    if body.fordig_test is not None:
        mobil["fordig_test"] = body.fordig_test
    if body.trailer_ljud is not None:
        mobil["trailer_ljud"] = body.trailer_ljud
    if body.hog_autostart is not None:
        mobil["hog_autostart"] = body.hog_autostart
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")
    await db.commit()
    return _installningar_ut(mobil)
