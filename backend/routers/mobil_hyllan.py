"""Scrob Mobil – Hyllan och Historik (fas 3). Fork-egen fil (grenen mobil).

- GET /mobil/hyllan: det jag har på NAS:en (i Jellyfin) och det jag lagt i
  Att se, som små poster (Y1–Y3). Filter och sortering sker i telefonen, så
  svaret har med det som behövs för alla sorteringar.
- GET /mobil/historik/sett: det jag sett men inte har på NAS:en, filmer och
  serier, senast sett först. Visas under Sett i Historik.
- GET /mobil/historik?till=YYYY-MM-DD: tidslinje per dag där avsnitt sedda i
  rad blir en rad (D1), och en affisch per dag till kalendern (D2). Kalendern
  visar fem veckor bakåt och slutar på idag (eller på till). Dagar räknas i
  svensk tid.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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


# ── Ren logik (testas i tests/test_mobil_hyllan.py) ──────────────────────────

def ar_av(datum: str | None) -> int | None:
    return int(datum[:4]) if datum and datum[:4].isdigit() else None


def lokal(utc_naiv: datetime) -> datetime:
    """Backend lagrar naiv UTC; dagar och klockslag visas i svensk tid."""
    return utc_naiv.replace(tzinfo=UTC).astimezone(TZ)


VECKOR = 5


def _las_datum(text: str) -> date:
    """YYYY-MM-DD som datum; allt annat ger 422."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(*map(int, m.groups()))
        except ValueError:
            pass
    raise HTTPException(status_code=422, detail="till ska vara YYYY-MM-DD")


def fonster(till: str | None, idag: date) -> tuple[date, date]:
    """Kalenderns fönster: från måndagen fyra veckor före tills vecka, till och med till.

    Utan till är det idag. Ett datum efter idag blir idag; framtiden har ingen historik.
    """
    slut = min(_las_datum(till), idag) if till else idag
    mandag = slut - timedelta(days=slut.weekday())
    return mandag - timedelta(weeks=VECKOR - 1), slut


def avsnitt_text(sasong: int | None, nummer: list[int]) -> str:
    """[5, 6, 7, 8] -> "Säsong 2, avsnitt 5–8"; [3] -> "Säsong 2, avsnitt 3"; [1, 3] -> "avsnitt 1 och 3"."""
    n = sorted(set(nummer))
    bas = f"Säsong {sasong}, " if sasong is not None else ""
    if not n:
        return bas.rstrip(", ")
    if len(n) == 1:
        return f"{bas}avsnitt {n[0]}"
    if n == list(range(n[0], n[-1] + 1)):
        return f"{bas}avsnitt {n[0]}–{n[-1]}"
    return f"{bas}avsnitt {', '.join(map(str, n[:-1]))} och {n[-1]}"


def sla_ihop(handelser: list[dict]) -> list[dict]:
    """D1: händelser i tidsordning (senast först) -> rader där avsnitt av samma
    serie och säsong i följd blir en rad."""
    rader: list[dict] = []
    for h in handelser:
        forra = rader[-1] if rader else None
        if (
            h["typ"] == "avsnitt" and forra and forra["typ"] == "avsnitt"
            and forra["serie_id"] == h["serie_id"] and forra["sasong"] == h["sasong"]
        ):
            forra["avsnitt"].append(h["avsnitt"])
            forra["fran"] = h["tid"]  # tidigaste tiden i raden
            continue
        rad = dict(h)
        if h["typ"] == "avsnitt":
            rad["avsnitt"] = [h["avsnitt"]]
        rad["fran"] = h["tid"]
        rader.append(rad)
    for r in rader:
        if r["typ"] == "avsnitt":
            r["text"] = avsnitt_text(r["sasong"], r["avsnitt"])
    return rader


# ── Hyllan ───────────────────────────────────────────────────────────────────

def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _senast(a: str | None, b: str | None) -> str | None:
    return max(filter(None, (a, b)), default=None)


def _forst(a: str | None, b: str | None) -> str | None:
    return min(filter(None, (a, b)), default=None)


def att_se_kvar(p: dict) -> bool:
    """I Att se och inte redan sedd. En sedd film visas inte under Att se (som
    Redo att se på Hem); en serie stannar, eftersom den kan vara påbörjad."""
    return bool(p["att_se"] and not (p["typ"] == "film" and p["senast_sett"]))


def pa_hyllan(p: dict) -> bool:
    """Hyllan är det jag har på NAS:en; Att se är ett eget filter där."""
    return bool(p["i_jellyfin"] or att_se_kvar(p))


def bara_sett(p: dict) -> bool:
    """Sett i Historik: sett någon gång, men finns inte på NAS:en."""
    return bool(p["senast_sett"] and not p["i_jellyfin"])


def _betygsnyckel(p: dict) -> tuple[str, int] | None:
    """(media_type, tmdb_id) i betygscachen för det som ligger kvar i Att se, annars None."""
    if not att_se_kvar(p) or not p.get("tmdb_id"):
        return None
    return ("movie" if p["typ"] == "film" else "show", p["tmdb_id"])


def satt_betyg(titlar: list[dict], cache: dict[tuple[str, int], dict | None]) -> list[tuple[str, int]]:
    """Lägger IMDb, kritiker och publik (cache: (media_type, tmdb_id) -> sanerade betyg) på det som
    ligger i Att se, så att Hyllan kan sorteras på dem. Returnerar det som saknas i cachen."""
    from routers.mobil_utforska import externa_betyg
    saknas: list[tuple[str, int]] = []
    for p in titlar:
        nyckel = _betygsnyckel(p)
        if nyckel is None:
            continue
        rad = cache.get(nyckel)
        p["betyg"] = externa_betyg(rad)
        if rad is None and nyckel not in saknas:
            saknas.append(nyckel)
    return saknas


# Håller kvar bakgrundsuppgifterna tills de är klara, annars kan de städas bort halvvägs.
_betygsuppgifter: set = set()


async def _betyg_for_att_se(db: AsyncSession, uid: int, titlar: list[dict]) -> None:
    """Betygen för Att se ur cachen. Det som saknas hämtas i bakgrunden (några åt gången, MDBList har
    en dagskvot), så nästa besök har fler."""
    from core import external_ratings
    from models.external_rating import ExternalRating
    from routers.mobil_utforska import MAX_BETYG_HAMTNING, _hamta_betyg_i_bakgrunden

    id_per_typ: dict[str, list[int]] = {"movie": [], "show": []}
    for mt, tmdb_id in filter(None, map(_betygsnyckel, titlar)):
        id_per_typ[mt].append(tmdb_id)
    cache: dict[tuple[str, int], dict | None] = {}
    for mt, ids in id_per_typ.items():
        for i in range(0, len(ids), 2000):
            for r in (await db.execute(
                select(ExternalRating).where(ExternalRating.media_type == mt, ExternalRating.tmdb_id.in_(ids[i:i + 2000]))
            )).scalars().all():
                cache[(r.media_type, r.tmdb_id)] = external_ratings.sanitize(r.ratings)
    saknas = satt_betyg(titlar, cache)[:MAX_BETYG_HAMTNING]
    api_key = await external_ratings.resolve_api_key(db, uid) if saknas else None
    if api_key:
        t = asyncio.get_running_loop().create_task(_hamta_betyg_i_bakgrunden(api_key, saknas))
        _betygsuppgifter.add(t)
        t.add_done_callback(_betygsuppgifter.discard)


@router.get("/hyllan")
async def hyllan(
    bakgrund: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.mobil_attse import schemalagg
    schemalagg(bakgrund, current_user.id)
    titlar = [p for p in await _poster(db, current_user.id) if pa_hyllan(p)]
    await _betyg_for_att_se(db, current_user.id, titlar)
    return {"titlar": titlar}


@router.get("/historik/sett")
async def historik_sett(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    titlar = sorted((p for p in await _poster(db, current_user.id) if bara_sett(p)),
                    key=lambda p: p["senast_sett"] or "", reverse=True)
    return {"titlar": titlar}


def _id_text(tmdb_id: int | None, tvdb_id: int | None) -> str:
    """Det en titel slås ihop på: TMDB-id i första hand, annars TVDB-id."""
    if tmdb_id:
        return f"t{tmdb_id}"
    if tvdb_id:
        return f"v{tvdb_id}"
    return ""


async def _poster(db: AsyncSession, uid: int) -> list[dict]:
    """Allt jag sett, har i Jellyfin eller lagt i Att se, en post per titel."""
    lang = await get_user_metadata_language(db, uid)
    poster: dict[tuple[str, str], dict] = {}

    def post(typ: str, tmdb_id: int | None, tvdb_id: int | None, titel: str, ar: int | None, affisch: str | None) -> dict | None:
        nyckel = (typ, _id_text(tmdb_id, tvdb_id))
        if not nyckel[1]:
            return None
        if nyckel not in poster:
            poster[nyckel] = {
                "typ": typ, "tmdb_id": tmdb_id, "tvdb_id": tvdb_id, "titel": titel, "ar": ar, "affisch": affisch,
                "senast_sett": None, "tillagd": None, "mitt_betyg": None, "i_jellyfin": False, "att_se": False,
                "att_se_tillagd": None, "betyg": None,
            }
        return poster[nyckel]

    # Sedda filmer
    filmer = (await db.execute(
        select(Media, func.max(WatchEvent.watched_at), func.min(WatchEvent.watched_at))
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, WatchEvent.completed == True, Media.media_type == MediaType.movie)  # noqa: E712
        .group_by(Media.id)
    )).all()
    film_ov = await get_media_translations(db, [m.id for m, _, _ in filmer], lang) if lang and filmer else {}
    for m, senast, forst in filmer:
        t = film_ov.get(m.id) or {}
        p = post("film", m.tmdb_id, m.tvdb_id, t.get("title") or m.title, ar_av(m.release_date), t.get("poster_path") or m.poster_path)
        if p:
            p["senast_sett"] = _senast(p["senast_sett"], _iso(senast))
            p["tillagd"] = _forst(p["tillagd"], _iso(forst))

    # Sedda serier (minst ett avsnitt)
    serier = (await db.execute(
        select(Show, func.max(WatchEvent.watched_at), func.min(WatchEvent.watched_at))
        .join(Media, Media.show_id == Show.id)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == uid, WatchEvent.completed == True)  # noqa: E712
        .group_by(Show.id)
    )).all()
    serie_ov = await get_show_translations(db, [s.id for s, _, _ in serier], lang) if lang and serier else {}
    for s, senast, forst in serier:
        t = serie_ov.get(s.id) or {}
        p = post("serie", s.tmdb_id, s.tvdb_id, t.get("title") or s.title, ar_av(s.first_air_date), t.get("poster_path") or s.poster_path)
        if p:
            p["senast_sett"] = _senast(p["senast_sett"], _iso(senast))
            p["tillagd"] = _forst(p["tillagd"], _iso(forst))

    # I Jellyfin (samlingen): filmer direkt, avsnitt räknas till sin serie
    for m, show, tillagd in (await db.execute(
        select(Media, Show, func.min(Collection.added_at))
        .join(Collection, Collection.media_id == Media.id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(Collection.user_id == uid)
        .group_by(Media.id, Show.id)
    )).all():
        if m.media_type == MediaType.movie:
            p = post("film", m.tmdb_id, m.tvdb_id, m.title, ar_av(m.release_date), m.poster_path)
        elif show is not None:
            p = post("serie", show.tmdb_id, show.tvdb_id, show.title, ar_av(show.first_air_date), show.poster_path)
        else:
            continue
        if p:
            p["i_jellyfin"] = True
            p["tillagd"] = _forst(p["tillagd"], _iso(tillagd))

    # Att se
    lista = await get_watchlist(db, uid)
    if lista:
        for m, tillagd in (await db.execute(
            select(Media, ListItem.added_at).join(ListItem, ListItem.media_id == Media.id)
            .where(ListItem.list_id == lista.id, ListItem.season_number.is_(None))
        )).all():
            if m.media_type not in (MediaType.movie, MediaType.series):
                continue
            typ = "film" if m.media_type == MediaType.movie else "serie"
            p = post(typ, m.tmdb_id, m.tvdb_id, m.title, ar_av(m.release_date), m.poster_path)
            if p:
                p["att_se"] = True
                p["att_se_tillagd"] = _senast(p["att_se_tillagd"], _iso(tillagd))
                if not p["senast_sett"]:
                    p["tillagd"] = _senast(p["tillagd"], _iso(tillagd))

    # Mina betyg på film och hela serier
    for mt, tmdb_id, tvdb_id, betyg in (await db.execute(
        select(Media.media_type, Media.tmdb_id, Media.tvdb_id, Rating.rating)
        .join(Rating, Rating.media_id == Media.id)
        .where(Rating.user_id == uid, Rating.season_number.is_(None), Media.media_type.in_([MediaType.movie, MediaType.series]))
    )).all():
        typ = "film" if mt == MediaType.movie else "serie"
        p = poster.get((typ, _id_text(tmdb_id, tvdb_id)))
        if p:
            p["mitt_betyg"] = betyg

    return sorted(poster.values(), key=lambda p: p["senast_sett"] or p["tillagd"] or "", reverse=True)


# ── Historik ─────────────────────────────────────────────────────────────────

def _utc_naiv(dag: date) -> datetime:
    """Midnatt svensk tid den dagen, som naiv UTC (så som tiderna lagras)."""
    return datetime(dag.year, dag.month, dag.day, tzinfo=TZ).astimezone(UTC).replace(tzinfo=None)


@router.get("/historik")
async def historik(
    till: str | None = Query(None, max_length=10),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    uid = current_user.id
    idag = datetime.now(TZ).date()
    fran, sista = fonster(till, idag)
    lang = await get_user_metadata_language(db, uid)

    rader = (await db.execute(
        select(WatchEvent.watched_at, Media, Show)
        .join(Media, Media.id == WatchEvent.media_id)
        .outerjoin(Show, Show.id == Media.show_id)
        .where(
            WatchEvent.user_id == uid,
            WatchEvent.completed == True,  # noqa: E712
            WatchEvent.watched_at >= _utc_naiv(fran),
            WatchEvent.watched_at < _utc_naiv(sista + timedelta(days=1)),
            Media.media_type.in_([MediaType.movie, MediaType.episode]),
        )
        .order_by(WatchEvent.watched_at.desc())
    )).all()

    film_ids = [m.id for _, m, _ in rader if m.media_type == MediaType.movie]
    show_ids = list({s.id for _, _, s in rader if s is not None})
    film_ov = await get_media_translations(db, film_ids, lang) if lang and film_ids else {}
    serie_ov = await get_show_translations(db, show_ids, lang) if lang and show_ids else {}
    betyg = {
        mid: r for mid, r in (await db.execute(
            select(Rating.media_id, Rating.rating).where(
                Rating.user_id == uid, Rating.media_id.in_(film_ids), Rating.season_number.is_(None),
            )
        )).all()
    } if film_ids else {}

    per_dag: dict[str, list[dict]] = {}
    for sett, m, s in rader:
        if sett is None:
            continue
        lt = lokal(sett)
        if m.media_type == MediaType.movie:
            t = film_ov.get(m.id) or {}
            h = {
                "typ": "film", "tmdb_id": m.tmdb_id, "titel": t.get("title") or m.title,
                "affisch": t.get("poster_path") or m.poster_path, "ar": ar_av(m.release_date),
                "mitt_betyg": betyg.get(m.id), "betyg_for": {"media_type": "movie", "media_id": m.id, "tmdb_id": m.tmdb_id},
            }
        elif s is not None:
            t = serie_ov.get(s.id) or {}
            h = {
                "typ": "avsnitt", "serie_id": s.id, "tmdb_id": s.tmdb_id, "tvdb_id": s.tvdb_id,
                "titel": t.get("title") or s.title, "affisch": t.get("poster_path") or s.poster_path,
                "sasong": m.season_number, "avsnitt": m.episode_number,
            }
        else:
            continue
        h["tid"] = lt.strftime("%H.%M")
        per_dag.setdefault(lt.date().isoformat(), []).append(h)

    dagar = [{"datum": d, "rader": sla_ihop(h)} for d, h in sorted(per_dag.items(), reverse=True)]
    # D2: den senast sedda titelns affisch per dag
    kalender = {d["datum"]: d["rader"][0]["affisch"] for d in dagar if d["rader"]}
    # Bläddring: fem veckor bakåt, eller framåt men aldrig förbi idag.
    nasta = None
    if sista < idag:
        nasta = min(sista + timedelta(weeks=VECKOR), idag).isoformat()
    return {
        "fran": fran.isoformat(),
        "till": sista.isoformat(),
        "idag": idag.isoformat(),
        "foregaende": (fran - timedelta(days=1)).isoformat(),
        "nasta": nasta,
        "dagar": dagar,
        "kalender": kalender,
        "summa": {
            "filmer": sum(1 for _, m, _ in rader if m.media_type == MediaType.movie),
            "avsnitt": sum(1 for _, m, _ in rader if m.media_type == MediaType.episode),
        },
    }
