"""Scrob Mobil – Hem (fas 1). Fork-egen fil (grenen mobil i glenninja/scrob).

Ett samlat anrop för startfliken, så att sidan bara behöver en förfrågan:

- nyss_sett: betygskön (H1, R3). Filmer och hela säsonger som setts klart den
  senaste veckan och saknar betyg, senast sett först. Säsonger räknas bara när
  hela säsongen har sänts och alla dess avsnitt är sedda.
- fortsatt: Next Up (H2) med antal avsnitt i säsongen, för förloppet.
- att_se: Att se-listan (H3), senast tillagt först.
- nytt: det som senast kommit in i Jellyfin och inte är sett (H4). Avsnitt av
  samma serie blir ett kort.
- kommer: kommande avsnitt och premiärer för serier jag följer (H5), ur
  Scrobs kalender. Bara cachen används, så Hem aldrig väntar på TMDB.

Överhoppade titlar sparas i user_settings.preferences["mobil"]["betyg_hoppa"],
så att inga egna migrationer behövs. Själva betyget sätts med POST /ratings.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from core.native_watchlist import get_watchlist
from core.rewatch import capped_season_episode_counts
from core.timeutil import utcnow
from core.translations import get_media_translations, get_show_translations, get_user_metadata_language
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.events import WatchEvent
from models.lists import ListItem
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User, UserSettings

router = APIRouter()

NYSS_SETT_DAGAR = 7
MAX_HOPPADE = 500
MAX_ATT_SE = 40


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


def gruppera_nytt(poster: list[dict], max_antal: int = 12) -> list[dict]:
    """H4: nyligen tillagt i ordning; avsnitt av samma serie slås ihop."""
    ut: list[dict] = []
    serier: dict[int, dict] = {}
    for p in poster:
        if p.get("watched"):
            continue
        if p.get("type") == "episode":
            sid = p.get("show_tmdb_id")
            if not sid:
                continue
            if sid in serier:
                serier[sid]["antal"] += 1
                continue
            kort = {
                "typ": "serie", "tmdb_id": sid, "titel": p.get("show_title") or "",
                "affisch": p.get("show_poster_path") or p.get("poster_path"),
                "sasong": p.get("season_number"), "avsnitt": p.get("episode_number"), "antal": 1,
            }
            serier[sid] = kort
        elif p.get("type") == "movie" and p.get("tmdb_id"):
            kort = {
                "typ": "film", "tmdb_id": p["tmdb_id"], "titel": p.get("title") or "",
                "affisch": p.get("poster_path"), "ar": _ar(p.get("release_date")),
            }
        else:
            continue
        ut.append(kort)
        if len(ut) >= max_antal:
            break
    for k in ut:
        if k["typ"] == "serie":
            k["text"] = f"{k['antal']} nya avsnitt" if k["antal"] > 1 else f"Säsong {k['sasong']}, avsnitt {k['avsnitt']}"
        else:
            k["text"] = f"Film från {k['ar']}" if k.get("ar") else "Film"
    return ut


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

async def _fortsatt(db: AsyncSession, user: User) -> list[dict]:
    # Upstreams Next Up, anropad direkt så att dold/släppt/osänt hanteras där.
    from routers.history import get_next_up

    data = await get_next_up(db=db, current_user=user, limit=None, include_hidden=False)
    poster = data.get("next_up", [])
    show_ids = list({p["show_id"] for p in poster if p.get("show_id")})
    shows = {}
    if show_ids:
        shows = {s.id: s for s in (await db.execute(select(Show).where(Show.id.in_(show_ids)))).scalars().all()}
    ut = []
    for p in poster:
        show = shows.get(p.get("show_id"))
        sd = _sasongsdata(show, p.get("season_number")) if show else {}
        ut.append({
            "show_id": p.get("show_id"),
            "show_tmdb_id": p.get("show_tmdb_id"),
            "titel": p.get("show_title") or p.get("title"),
            "avsnitt_titel": p.get("title"),
            "sasong": p.get("season_number"),
            "avsnitt": p.get("episode_number"),
            "antal_i_sasong": sd.get("episode_count"),
            "avsnitt_kvar": p.get("episodes_left"),
            "affisch": p.get("show_poster_path"),
            "bild": p.get("poster_path") or p.get("show_backdrop_path"),
            "sands": p.get("release_date"),
        })
    return ut


# ── Att se ───────────────────────────────────────────────────────────────────

async def _att_se(db: AsyncSession, user_id: int, lang: str | None) -> dict:
    lista = await get_watchlist(db, user_id)
    if lista is None:
        return {"list_id": None, "poster": []}
    rader = (await db.execute(
        select(ListItem)
        .options(selectinload(ListItem.media).selectinload(Media.show))
        .where(ListItem.list_id == lista.id)
        .order_by(desc(ListItem.added_at))
        .limit(MAX_ATT_SE)
    )).scalars().all()
    oversatt = await get_media_translations(db, [r.media_id for r in rader], lang) if lang else {}
    poster = []
    for r in rader:
        m = r.media
        t = oversatt.get(m.id) or {}
        poster.append({
            "list_item_id": r.id,
            "media_id": m.id,
            "typ": "film" if m.media_type == MediaType.movie else "serie",
            "tmdb_id": m.tmdb_id,
            "tvdb_id": m.tvdb_id,
            "titel": t.get("title") or m.title,
            "ar": _ar(m.release_date),
            "affisch": t.get("poster_path") or m.poster_path or (m.show.poster_path if m.show else None),
        })
    return {"list_id": lista.id, "poster": poster}


# ── Endpoints ────────────────────────────────────────────────────────────────

async def _nytt(db: AsyncSession, user: User) -> list[dict]:
    from routers.media import recently_added
    try:
        svar = await recently_added(type=None, limit=60, db=db, current_user=user)
    except Exception:
        return []
    return gruppera_nytt([{**p, "type": getattr(p.get("type"), "value", p.get("type"))} for p in svar.get("results", [])])


async def _kommer(db: AsyncSession, user: User) -> list[dict]:
    from routers.calendar import get_calendar
    try:
        svar = await get_calendar(cached_only=True, sonarr_only=False, sonarr_monitored=False, days=60, db=db, current_user=user)
    except Exception:
        return []
    return kommande((svar.get("calendar") or {}).get("entries", []), datetime.now(ZoneInfo("Europe/Stockholm")).date())


@router.get("/hem")
async def hem(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    lang = await get_user_metadata_language(db, current_user.id)
    nyss = await _nyss_sett(db, current_user.id, set(_hoppade(settings)), lang)
    fortsatt = await _fortsatt(db, current_user)
    att_se = await _att_se(db, current_user.id, lang)
    nytt = await _nytt(db, current_user)
    kommer = await _kommer(db, current_user)
    return {"nyss_sett": nyss, "fortsatt": fortsatt, "att_se": att_se, "nytt": nytt, "kommer": kommer}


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


class InstallningarIn(BaseModel):
    tema: str = Field(..., pattern=r"^(biograf|streaming|scrob)$")


@router.get("/installningar")
async def hamta_installningar(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _settings(db, current_user.id)
    mobil = ((settings.preferences or {}) if settings else {}).get("mobil") or {}
    tema = mobil.get("tema")
    return {"tema": tema if tema in TEMAN else "biograf"}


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
    mobil["tema"] = body.tema
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")
    await db.commit()
    return {"tema": body.tema}
