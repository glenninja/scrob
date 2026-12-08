"""Scrob Mobil – Utforska, sök och titelsidan (fas 2). Fork-egen fil (grenen mobil).

Varje vy får ett samlat, smalt svar:

- GET /mobil/utforska: utvalda (U1), för dig med motivering från mina betyg
  (U2) och populärt just nu för filmer och serier (U3). Varje kort har status
  (U5) och IMDb/RT ur cachen (U4).
- GET /mobil/sok?q=: titlar och personer (U6).
- GET /mobil/person/{id}: personens titlar, för träffar på personer.
- GET /mobil/titel/{film|serie}/{tmdb_id}: titelsidan (T1, T2, T4, T5).
- POST/DELETE /mobil/att-se: lägg till eller ta bort i Att se med typ och TMDB-id.

Begäran (Radarr/Sonarr) och push kommer i ett senare steg. Listorna från TMDB
cachas en stund per användare; status, Att se och betyg räknas alltid om.
"""

from __future__ import annotations

import asyncio
import logging
import itertools
import re
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core import external_ratings, tmdb
from core.native_watchlist import get_watchlist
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
from routers import mobil_fordig

router = APIRouter()

CACHE_SEK = 15 * 60
MAX_FROER = 6          # högst så många av mina betyg används som frö till För dig
MAX_FOR_DIG = 15         # veckans hög i För dig (det som redan finns eller är sett tas bort vid visning)
MAX_UTVALDA = 5
MAX_POPULART = 20
MAX_BETYG_HAMTNING = 12  # MDBList-anrop i bakgrunden per laddning (kvot: 1000/dag)
MIN_ROSTER = 100       # förslag med färre TMDB-röster är för okända för att lita på
MIN_SNITT = 6.5
# Nyheter, reality och pratshower: aldrig förslag och inte personens "titlar".
UTESLUTNA_GENRER = {10763, 10764, 10767}
MIN_PERSON_POPULARITET = 3.0  # okända namn som bara råkar matcha visas inte

_cache: dict[tuple[int, str], tuple[float, dict]] = {}


# ── Ren logik (testas i tests/test_mobil_utforska.py) ─────────────────────────

def ar_av(datum: str | None) -> int | None:
    return int(datum[:4]) if datum and datum[:4].isdigit() else None


def betyg_text(betyg: float) -> str:
    """9.0 -> "9", 7.5 -> "7,5"."""
    return str(int(betyg)) if float(betyg).is_integer() else f"{betyg:.1f}".replace(".", ",")


def kort_fran_tmdb(r: dict, typ: str | None = None) -> dict | None:
    """Ett kort ur ett TMDB-resultat (trending, recommendations, search/multi)."""
    mt = typ or {"movie": "film", "tv": "serie"}.get(r.get("media_type") or "")
    if mt not in ("film", "serie") or not r.get("id"):
        return None
    return {
        "typ": mt,
        "tmdb_id": r["id"],
        "titel": r.get("title") or r.get("name") or "",
        "ar": ar_av(r.get("release_date") or r.get("first_air_date")),
        "datum": r.get("release_date") or r.get("first_air_date"),
        "affisch": r.get("poster_path"),
        "bakgrund": r.get("backdrop_path"),
        "oversikt": r.get("overview") or "",
        "popularitet": r.get("popularity") or 0,
        "genrer": [g for g in (r.get("genre_ids") or []) if isinstance(g, int)],
    }


def bra_forslag(r: dict) -> bool:
    """Ett TMDB-förslag som är känt och omtyckt nog att visa."""
    if set(r.get("genre_ids") or []) & UTESLUTNA_GENRER:
        return False
    return (r.get("vote_count") or 0) >= MIN_ROSTER and (r.get("vote_average") or 0) >= MIN_SNITT


def blanda_rattvist(per_fro: list[tuple[str, list[dict]]], max_antal: int, utesluten: set[tuple[str, int]]) -> list[dict]:
    """Ta förslag i tur och ordning från varje frö, så att inte ett enda betyg tar över.

    per_fro: [(motivering, [kort, ...]), ...] i fröordning.
    """
    ut: list[dict] = []
    sedda = set(utesluten)
    index = [0] * len(per_fro)
    while len(ut) < max_antal:
        lade_till = False
        for i, (varfor, kort) in enumerate(per_fro):
            while index[i] < len(kort):
                k = kort[index[i]]
                index[i] += 1
                nyckel = (k["typ"], k["tmdb_id"])
                if nyckel in sedda:
                    continue
                sedda.add(nyckel)
                ut.append({**k, "varfor": varfor})
                lade_till = True
                break
            if len(ut) >= max_antal:
                break
        if not lade_till:
            break
    return ut


def nyckel_for(typ: str, tmdb_id: int) -> str:
    return f"{typ}:{tmdb_id}"


def ovilja(ej: list[dict]) -> dict[int, int]:
    """Hur många titlar jag sagt Inte intresserad till, per genre."""
    antal: dict[int, int] = {}
    for e in ej:
        for g in e.get("genrer") or []:
            antal[g] = antal.get(g, 0) + 1
    return antal


def sortera_bort_ovilja(kort: list[dict], antal: dict[int, int], grans: int = 2) -> list[dict]:
    """U9 "färre liknande": kort i genrer jag ofta valt bort hamnar sist (stabilt)."""
    def straff(k: dict) -> int:
        return sum(antal.get(g, 0) for g in k.get("genrer") or [] if antal.get(g, 0) >= grans)
    return sorted(kort, key=straff)


def motivering(k: dict, idag: date) -> str:
    """Varför ett populärt kort är utvalt, när det inte kommer från mina betyg."""
    d = k.get("datum")
    if d:
        try:
            dag = date.fromisoformat(d[:10])
        except ValueError:
            dag = None
        if dag and dag > idag:
            return f"Premiär {dag.day} {MANADER[dag.month - 1]}"
        if dag and (idag - dag).days <= 45:
            return "Ny film, populär just nu" if k["typ"] == "film" else "Ny serie, populär just nu"
    return "Populär just nu"


MANADER = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"]


def status_for(tillstand: dict) -> str | None:
    """U5: "jellyfin", "begard" eller None. "hamtas" sätts av _berika ur kön i Radarr/Sonarr."""
    if (tillstand.get("collection_pct") or 0) > 0 or tillstand.get("in_library_collection"):
        return "jellyfin"
    if tillstand.get("is_monitored"):
        return "begard"
    return None


def externa_betyg(ratings: dict | None) -> dict | None:
    """IMDb (0–10), RT kritiker och RT publik (procent) ur MDBList-cachen."""
    if not ratings:
        return None
    def v(nyckel: str):
        e = ratings.get(nyckel) or {}
        return e.get("value")
    ut = {"imdb": v("imdb"), "rt": v("tomatometer"), "rt_publik": v("popcornmeter")}
    return ut if any(x is not None for x in ut.values()) else None


# ── Tillstånd: status, Att se, sett, mitt betyg ──────────────────────────────

async def _ko_karta(db: AsyncSession, user_id: int) -> tuple[dict, dict]:
    """Det som laddas ner i Radarr och Sonarr just nu: (filmer, serier), TMDB-id ->
    (storlek, kvar). Kön sparas en minut (mobil_kallor), så det här går fort."""
    from core import mobil_kallor
    from routers.media import _get_global_settings
    from routers.mobil_hem import _las_konfig, _settings

    try:
        settings, gs = await _settings(db, user_id), await _get_global_settings(db)
        radarr = _las_konfig(settings, gs, url="radarr_url", token="radarr_token")
        sonarr = _las_konfig(settings, gs, url="sonarr_url", token="sonarr_token")

        async def tom() -> list:
            return []

        r, s = await asyncio.gather(
            mobil_kallor.ko_poster(*radarr) if radarr else tom(),
            mobil_kallor.ko_poster(*sonarr) if sonarr else tom(),
        )
        return mobil_kallor.ko_per_tmdb(r, "movie"), mobil_kallor.ko_per_tmdb(s, "series")
    except Exception:
        return {}, {}


async def _berika(db: AsyncSession, user_id: int, kort: list[dict], vanta_betyg: int = 0) -> list[dict]:
    """Lägger till status, att_se, sett, mitt_betyg och betyg (IMDb/RT) på korten."""
    if not kort:
        return kort
    from routers.media import enrich_with_state

    tmp = [{"type": "movie" if k["typ"] == "film" else "series", "tmdb_id": k["tmdb_id"]} for k in kort]
    await enrich_with_state(db, user_id, tmp)
    lista = await get_watchlist(db, user_id)
    lista_id = lista.id if lista else None

    par = [("movie" if k["typ"] == "film" else "show", k["tmdb_id"]) for k in kort]
    cache = {
        (r.media_type, r.tmdb_id): r
        for r in (await db.execute(
            select(ExternalRating).where(or_(*[
                and_(ExternalRating.media_type == mt, ExternalRating.tmdb_id == tid) for mt, tid in set(par)
            ]))
        )).scalars().all()
    }

    # De första korten (utvalda) väntar på färska betyg; resten hämtas i bakgrunden.
    api_key = await external_ratings.resolve_api_key(db, user_id)
    if api_key and vanta_betyg:
        farska = await asyncio.gather(*[_externa_ra(api_key, mt, tid) for mt, tid in par[:vanta_betyg]])
        for (mt, tid), f in zip(par[:vanta_betyg], farska):
            if f:
                cache[(mt, tid)] = f
    if api_key:
        saknas = [p for p in par[vanta_betyg:] if p not in cache][:MAX_BETYG_HAMTNING]
        if saknas:
            asyncio.get_running_loop().create_task(_hamta_betyg_i_bakgrunden(api_key, saknas))

    from core.mobil_kallor import procent
    ko_film, ko_serie = await _ko_karta(db, user_id)
    for k, t, p in zip(kort, tmp, par):
        k["status"] = status_for(t)
        # Hämtas: det som inte finns i Jellyfin men ligger i kön, med procent.
        ko = (ko_film if k["typ"] == "film" else ko_serie).get(k["tmdb_id"])
        if ko and k["status"] != "jellyfin":
            k["status"] = "hamtas"
            k["procent"] = procent(*ko)
        k["att_se"] = bool(lista_id and lista_id in (t.get("in_lists") or []))
        k["sett"] = bool(t.get("watched"))
        k["mitt_betyg"] = t.get("user_rating")
        rad = cache.get(p)
        k["betyg"] = externa_betyg(rad if isinstance(rad, dict) else (external_ratings.sanitize(rad.ratings) if rad else None))
        k.pop("popularitet", None)
    return kort


async def _hamta_betyg_i_bakgrunden(api_key: str, par: list[tuple[str, int]]) -> None:
    sem = asyncio.Semaphore(3)

    async def en(mt: str, tid: int) -> None:
        async with sem:
            try:
                async with AsyncSessionLocal() as s:
                    await external_ratings.get_ratings(s, api_key, mt, tid)
            except Exception:
                pass

    await asyncio.gather(*[en(mt, tid) for mt, tid in par])


# ── Utforska ─────────────────────────────────────────────────────────────────

async def _froer(db: AsyncSession, user_id: int, lang: str | None) -> list[tuple[str, str, int, str]]:
    """Mina senaste höga betyg: [(motivering, typ, tmdb_id, titel)]."""
    rader = (await db.execute(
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
    ut: list[tuple[str, str, int, str]] = []
    sedda: set[tuple[str, int]] = set()
    for r, m in rader:
        typ = "film" if m.media_type == MediaType.movie else "serie"
        if (typ, m.tmdb_id) in sedda:
            continue
        sedda.add((typ, m.tmdb_id))
        namn = m.title
        if r.season_number:
            namn = f"{m.title} säsong {r.season_number}"
        ut.append((f"Eftersom du gav {namn} {betyg_text(r.rating)}", typ, m.tmdb_id, m.title))
        if len(ut) >= MAX_FROER:
            break
    return ut


async def _sedda_tmdb(db: AsyncSession, user_id: int) -> set[tuple[str, int]]:
    """Filmer och serier jag sett något av eller betygsatt – föreslås inte i För dig."""
    filmer = (await db.execute(
        select(Media.tmdb_id).join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == user_id, Media.media_type == MediaType.movie, Media.tmdb_id.isnot(None))
        .distinct()
    )).scalars().all()
    serier = (await db.execute(
        select(Show.tmdb_id).join(Media, Media.show_id == Show.id)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(WatchEvent.user_id == user_id, Show.tmdb_id.isnot(None))
        .distinct()
    )).scalars().all()
    betygsatta = (await db.execute(
        select(Media.media_type, Media.tmdb_id).join(Rating, Rating.media_id == Media.id)
        .where(Rating.user_id == user_id, Media.tmdb_id.isnot(None))
    )).all()
    ut = {("film", t) for t in filmer} | {("serie", t) for t in serier}
    ut |= {("film" if mt == MediaType.movie else "serie", t) for mt, t in betygsatta if mt in (MediaType.movie, MediaType.series)}
    return ut


async def _listor(db: AsyncSession, user_id: int, lang: str | None) -> dict:
    """Det som kommer från TMDB. Cachas CACHE_SEK per användare."""
    nyckel = (user_id, lang or "")
    hit = _cache.get(nyckel)
    if hit and time.monotonic() - hit[0] < CACHE_SEK:
        return hit[1]

    from routers.media import _dropped_tmdb_ids, get_user_tmdb_key
    api_key = await get_user_tmdb_key(db, user_id)
    froer = await _froer(db, user_id, lang)
    # Fas 3: det jag nyss begärt eller lagt i Att se från högen blir också frön.
    signaler = _mobil_prefs(await _installningar(db, user_id)).get("fordig_signaler") or []
    i_froer = {(typ, tid) for _, typ, tid, _ in froer}
    for sg in mobil_fordig.signal_froer(signaler):
        if (sg["typ"], sg["tmdb_id"]) in i_froer:
            continue
        namn = sg.get("titel") or ""
        varfor = f"Eftersom du begärde {namn}" if sg["handling"] == "begar" else f"Eftersom du lade {namn} i Att se"
        froer.append((varfor, sg["typ"], sg["tmdb_id"], namn))

    async def recs(typ: str, tid: int) -> dict:
        if typ == "film":
            return await tmdb._get(f"{tmdb.TMDB_BASE}/movie/{tid}/recommendations", headers=tmdb.get_headers(api_key),
                                   params={"language": lang} if lang else None)
        return await tmdb._get(f"{tmdb.TMDB_BASE}/tv/{tid}/recommendations", headers=tmdb.get_headers(api_key),
                               params={"language": lang} if lang else None)

    def lista(vag: str, **extra) -> "asyncio.Future":
        params = {"page": 1, "region": "SE", **extra}
        if lang:
            params["language"] = lang
        return tmdb._get(f"{tmdb.TMDB_BASE}/{vag}", headers=tmdb.get_headers(api_key), params=params)

    svar = await asyncio.gather(
        tmdb.get_trending_movies("week", api_key=api_key, language=lang),
        tmdb.get_trending_shows("week", api_key=api_key, language=lang),
        lista("movie/upcoming"),
        # Nya serier: premiär de senaste 90 dagarna, inga såpor, barn- eller pratprogram.
        # (Nya säsonger av det jag följer syns redan i Fortsätt och Kommer snart på Hem.)
        lista(
            "discover/tv",
            sort_by="popularity.desc",
            **{
                "first_air_date.gte": (date.today() - timedelta(days=90)).isoformat(),
                "first_air_date.lte": date.today().isoformat(),
                "vote_count.gte": 20,
                "without_genres": "10762,10763,10764,10766,10767",
            },
        ),
        *[recs(typ, tid) for _, typ, tid, _ in froer],
        return_exceptions=True,
    )
    def resultat(s) -> list[dict]:
        return s.get("results", []) if isinstance(s, dict) else []

    filmer = [k for r in resultat(svar[0]) if (k := kort_fran_tmdb(r, "film"))]
    serier = [k for r in resultat(svar[1]) if (k := kort_fran_tmdb(r, "serie"))]
    idag_iso = date.today().isoformat()
    snart_bio = sorted(
        [k for r in resultat(svar[2]) if (k := kort_fran_tmdb(r, "film")) and (k["datum"] or "") > idag_iso and k["affisch"]],
        key=lambda k: k["datum"],
    )
    nya_serier = [
        k for r in resultat(svar[3])
        if not set(r.get("genre_ids") or []) & UTESLUTNA_GENRER
        and (k := kort_fran_tmdb(r, "serie")) and k["affisch"]
    ]
    per_fro = [
        (varfor, [{**k, "liknar": f"Liknar {namn}"} for r in resultat(s) if bra_forslag(r) and (k := kort_fran_tmdb(r, typ))])
        for (varfor, typ, _, namn), s in zip(froer, svar[4:])
    ]

    sedda = await _sedda_tmdb(db, user_id)
    dropped_film, dropped_serie = await _dropped_tmdb_ids(db, user_id)
    utesluten = sedda | {("film", t) for t in dropped_film} | {("serie", t) for t in dropped_serie}
    for_dig = blanda_rattvist(per_fro, MAX_FOR_DIG, utesluten)

    # Utvalda: två från För dig och resten från det mest populära, alla med bakgrundsbild.
    idag = date.today()
    utvalda: list[dict] = []
    valda: set[tuple[str, int]] = set()
    for k in for_dig:
        if k.get("bakgrund") and len(utvalda) < 2:
            utvalda.append(dict(k))
            valda.add((k["typ"], k["tmdb_id"]))
    populara = sorted(
        [k for k in filmer[:10] + serier[:10] if k.get("bakgrund") and (k["typ"], k["tmdb_id"]) not in utesluten],
        key=lambda k: -k["popularitet"],
    )
    for k in populara:
        if len(utvalda) >= MAX_UTVALDA:
            break
        if (k["typ"], k["tmdb_id"]) in valda:
            continue
        utvalda.append({**k, "varfor": motivering(k, idag)})
        valda.add((k["typ"], k["tmdb_id"]))

    data = {
        "utvalda": utvalda,
        "for_dig": for_dig,
        "filmer": filmer[:MAX_POPULART],
        "serier": serier[:MAX_POPULART],
        "snart_bio": snart_bio[:MAX_POPULART],
        "nya_serier": nya_serier[:MAX_POPULART],
        "har_froer": bool(froer),
        # För högen i För dig, som filtreras efter inställningarna (mobil_fordig.passar).
        "for_dig_pool": per_fro,
        "utesluten": utesluten,
    }
    _cache[nyckel] = (time.monotonic(), data)
    return data


# ── Utvalt med logotyp, textlös affisch och trailer ──────────────────────────

EXTRA_SEK = 24 * 3600
_extra: dict[tuple[str, int, str], tuple[float, dict]] = {}


def basta_bild(bilder: list[dict], sprak: list[str | None]) -> str | None:
    """Den bäst röstade bilden på det första språket i `sprak` som har någon."""
    for s in sprak:
        # Textlösa bilder har inget språk (null, ibland "xx").
        traff = [b for b in bilder if (b.get("iso_639_1") if b.get("iso_639_1") != "xx" else None) == s and b.get("file_path")]
        if traff:
            return max(traff, key=lambda b: (b.get("vote_average") or 0, b.get("width") or 0))["file_path"]
    return None


MIN_LOGO_FORMAT = 1.5  # bredd/höjd: emblem utan titelns namn är ungefär kvadratiska


def bred_logo(logos: list[dict], sprak: list[str | None]) -> str | None:
    """Bästa logotypen som är bred nog att vara titelns namn och inte bara ett emblem."""
    def format_(b: dict) -> float:
        if b.get("aspect_ratio"):
            return float(b["aspect_ratio"])
        return (b.get("width") or 0) / max(1, b.get("height") or 1)
    breda = [b for b in logos if format_(b) >= MIN_LOGO_FORMAT]
    # PNG före SVG på samma språk: TMDB:s PNG-kopior av SVG-logotyper blir ibland tomma,
    # och Safari kan inte mäta SVG:er.
    for s in sprak:
        pa_sprak = [b for b in breda if (b.get("iso_639_1") if b.get("iso_639_1") != "xx" else None) == s]
        if pa_sprak:
            ej_svg = [b for b in pa_sprak if not str(b.get("file_path") or "").lower().endswith(".svg")]
            return basta_bild(ej_svg or pa_sprak, [s])
    return None


async def _utvalda_extra(api_key: str | None, lang: str | None, kort: list[dict]) -> None:
    """Lägger till logo, textlös affisch och trailer på korten i Utvalt (cachas ett dygn)."""
    kod = (lang or "").split("-")[0].lower() or None

    async def en(k: dict) -> None:
        nyckel = (k["typ"], k["tmdb_id"], lang or "")
        hit = _extra.get(nyckel)
        if not hit or time.monotonic() - hit[0] > EXTRA_SEK:
            kind = "movie" if k["typ"] == "film" else "tv"
            sprak = ",".join(dict.fromkeys(x for x in (kod, "en", "null") if x))
            try:
                bilder, videor = await asyncio.gather(
                    tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{k['tmdb_id']}/images", headers=tmdb.get_headers(api_key),
                              params={"include_image_language": sprak}),
                    tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{k['tmdb_id']}/videos", headers=tmdb.get_headers(api_key)),
                )
            except Exception:
                return
            bilder, videor = bilder or {}, (videor or {}).get("results") or []
            trailer = (tmdb.pick_trailer(videor, lang) if lang else None) or tmdb.pick_trailer(videor)
            hit = (time.monotonic(), {
                "logo": bred_logo(bilder.get("logos") or [], [kod, "en", None]),
                "affisch_textlos": basta_bild(bilder.get("posters") or [], [None]),
                "trailer": trailer["key"] if trailer else None,
            })
            _extra[nyckel] = hit
        k.update(hit[1])

    await asyncio.gather(*(en(k) for k in kort))


HOG_FALT = ("typ", "tmdb_id", "titel", "ar", "datum", "affisch", "bakgrund", "genrer", "varfor", "liknar")


def _mobil_prefs(settings) -> dict:
    return dict(((settings.preferences or {}) if settings else {}).get("mobil") or {})


async def _bygg_hog(db: AsyncSession, user_id: int, mobil: dict, val: dict, api_key: str | None, lang: str | None,
                    listor: dict) -> list[dict]:
    """En ny hög: förslag som passar valen, inte visats i högen förut och inte redan finns,
    är begärda, ligger i Att se, är sedda eller bortvalda."""
    redan = set(mobil.get("fordig_visade") or []) | (listor.get("utesluten") or set())
    pool = [(v, [k for k in ks if mobil_fordig.passar(k, val)]) for v, ks in listor.get("for_dig_pool") or []]
    kandidater = [{f: k.get(f) for f in HOG_FALT} for k in blanda_rattvist(pool, MAX_FOR_DIG * 4, redan)]
    berikade = await _berika(db, user_id, [dict(k) for k in kandidater])
    ok = {(k["typ"], k["tmdb_id"]) for k in berikade if not mobil_fordig.ska_doljas(k)}
    # Fas 3: bäst matchning mot mina svep och valda genrer först, nyare titlar med försprång.
    hog = mobil_fordig.sortera_efter_smak(
        [k for k in kandidater if (k["typ"], k["tmdb_id"]) in ok],
        mobil.get("fordig_signaler") or [], val, datetime.now(timezone.utc),
    )[:MAX_FOR_DIG]
    if hog:
        await mobil_fordig.berika_hog(api_key, lang, hog)
    return hog


async def _period_listor(db: AsyncSession, user_id: int, settings, api_key: str | None, lang: str | None,
                         listor: dict) -> tuple[list[dict], list[dict], dict]:
    """Utvalt hålls fast en dag eller vecka (inställningarna) och högen i För dig tills den är
    genomsvept. Båda sparas i preferences; högen görs om när valen ändras."""
    from sqlalchemy.orm.attributes import flag_modified
    mobil = _mobil_prefs(settings)
    val = mobil_fordig.rensa_val(mobil.get("fordig_val"))
    idag = date.today()
    andrat = False

    # Utvalt
    u_nyckel = f"{mobil_fordig.period_for(val['utvalt_takt'], idag)}|{lang or ''}"
    u_sparad = mobil.get("utvalt") or {}
    if u_sparad.get("nyckel") == u_nyckel and u_sparad.get("kort"):
        utvalda = [dict(k) for k in u_sparad["kort"]]
    else:
        utvalda = [{f: v for f, v in k.items() if f != "popularitet"} for k in listor["utvalda"]]
        if utvalda:
            mobil["utvalt"] = {"nyckel": u_nyckel, "kort": utvalda}
            andrat = True
        utvalda = [dict(k) for k in utvalda]

    # För dig: högen ligger kvar tills den är genomsvept (se utforska) eller valen ändras.
    h_nyckel = f"{mobil_fordig.val_nyckel(val)}|{lang or ''}"
    h_sparad = mobil.get("fordig") or {}
    if h_sparad.get("nyckel") == h_nyckel and h_sparad.get("kort"):
        hog = [dict(k) for k in h_sparad["kort"]]
    else:
        hog = await _bygg_hog(db, user_id, mobil, val, api_key, lang, listor)
        if hog:
            mobil["fordig"] = {"nyckel": h_nyckel, "kort": hog}
            andrat = True
        hog = [dict(k) for k in hog]

    if andrat and settings is not None:
        prefs = dict(settings.preferences or {})
        prefs["mobil"] = mobil
        settings.preferences = prefs
        flag_modified(settings, "preferences")
        await db.commit()
    return utvalda, hog, val


MAX_VISADE = 300


def _minns_visade(mobil: dict, kort: list[dict]) -> bool:
    """Kommer ihåg titlar som visats i högen, så att Återställ kan ta bort valen för dem."""
    visade = list(mobil.get("fordig_visade") or [])
    nya = [nyckel_for(k["typ"], k["tmdb_id"]) for k in kort]
    nya = [n for n in nya if n not in visade]
    if not nya:
        return False
    mobil["fordig_visade"] = (visade + nya)[-MAX_VISADE:]
    return True


async def _testhog(db: AsyncSession, user_id: int, api_key: str | None, lang: str | None, listor: dict, bort: set) -> list[dict]:
    """Testläget: 15 populära nya filmer och serier med trailer (veckans trendande och nya serier),
    blandade. Det som redan finns eller är sett tas inte med. Byggs en gång och sparas, så att
    samma kort (och deras nedladdade trailers) kommer tillbaka; Återställ valen gör dem svepbara igen."""
    from core.timeutil import utcnow
    i_ar = utcnow().year
    sett: set = set()
    kandidater: list[dict] = []
    kallor = [listor.get(n) or [] for n in ("filmer", "nya_serier", "serier")]
    for rad in itertools.zip_longest(*kallor):
        for k in rad:
            if not k:
                continue
            n = nyckel_for(k["typ"], k["tmdb_id"])
            if n in sett or n in bort:
                continue
            sett.add(n)
            kandidater.append({f: k.get(f) for f in HOG_FALT})
    # Nya först (i år och i fjol), äldre bara om det inte räcker.
    kandidater.sort(key=lambda k: int(k.get("ar") or 0) < i_ar - 1)
    berikade = await _berika(db, user_id, kandidater[: MAX_FOR_DIG * 3])
    hog = [k for k in berikade if not mobil_fordig.ska_doljas(k)][: MAX_FOR_DIG * 2]
    await mobil_fordig.berika_hog(api_key, lang, hog)
    hog = ([k for k in hog if k.get("trailer")] or hog)[:MAX_FOR_DIG]
    for k in hog:
        k["liknar"] = "Testförslag"
    return hog


def _kopia(kort: list[dict]) -> list[dict]:
    return [dict(k) for k in kort]


@router.get("/utforska")
async def utforska(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    _senast_byggd[current_user.id] = time.monotonic()
    return await _bygg_utforska(db, current_user.id)


async def _bygg_utforska(db: AsyncSession, user_id: int) -> dict:
    """Allt i Utforska. Körs vid besök, och i bakgrunden (forvarm) så att Utvalt och högen,
    och deras trailers, är klara innan jag kommer dit."""
    lang = await get_user_metadata_language(db, user_id)
    listor = await _listor(db, user_id, lang)
    settings = await _installningar(db, user_id)
    ej = _ej_intresserad(settings)
    bort = {e["nyckel"] for e in ej}
    antal = ovilja(ej)

    def rensa(kort: list[dict]) -> list[dict]:
        return [dict(k) for k in kort if nyckel_for(k["typ"], k["tmdb_id"]) not in bort]

    from routers.media import get_user_tmdb_key
    tmdb_nyckel = await get_user_tmdb_key(db, user_id)
    utvalda, hog, val = await _period_listor(db, user_id, settings, tmdb_nyckel, lang, listor)
    utvalda = await _berika(db, user_id, rensa(utvalda), vanta_betyg=MAX_UTVALDA)
    await _utvalda_extra(tmdb_nyckel, lang, utvalda)
    # För dig är den sparade högen. Det som redan visas överst upprepas inte, och det som redan
    # finns, är begärt, ligger i Att se eller är sett hoppas över. När allt är svept kommer en ny.
    i_utvalda = {(k["typ"], k["tmdb_id"]) for k in utvalda}
    mobil = _mobil_prefs(settings)
    test = bool(mobil.get("fordig_test"))
    bytt = False
    if test:
        # Samma testhög varje gång (alla 15 visas, även de som redan svepts).
        sparad = mobil.get("fordig_testhog") or []
        if not sparad:
            sparad = await _testhog(db, user_id, tmdb_nyckel, lang, listor, bort | {nyckel_for(t, i) for t, i in i_utvalda})
            if sparad:
                mobil["fordig_testhog"] = _kopia(sparad)
                bytt = True
        for_dig = await _berika(db, user_id, _kopia(sparad))
        hog = for_dig
    else:
        async def synliga(h: list[dict]) -> list[dict]:
            kort = sortera_bort_ovilja([k for k in rensa(h) if (k["typ"], k["tmdb_id"]) not in i_utvalda], antal)
            return [k for k in await _berika(db, user_id, kort) if not mobil_fordig.ska_doljas(k)]
        for_dig = await synliga(hog)
        if not for_dig:
            # Genomsvept: en ny hög direkt.
            _minns_visade(mobil, hog)
            ny = await _bygg_hog(db, user_id, mobil, val, tmdb_nyckel, lang, listor)
            if ny:
                mobil["fordig"] = {"nyckel": f"{mobil_fordig.val_nyckel(val)}|{lang or ''}", "kort": ny}
                hog = ny
                bytt = True
                for_dig = await synliga(hog)
    if settings is not None and (_minns_visade(mobil, hog) or bytt):
        from sqlalchemy.orm.attributes import flag_modified
        prefs = dict(settings.preferences or {})
        prefs["mobil"] = mobil
        settings.preferences = prefs
        flag_modified(settings, "preferences")
        await db.commit()
    from routers.mobil_hem import styrning_for
    # Trailers som egna filer (utan YouTubes knappar): det som är hämtat märks, resten hämtas.
    from routers import mobil_trailerfil
    mobil_trailerfil.markera(utvalda)
    mobil_trailerfil.markera(for_dig)
    mobil_trailerfil.forbered(
        [k.get("trailer") for k in utvalda + for_dig],
        {k["trailer"]: f"{var} · {k.get('titel') or ''}" for var, lista in (("För dig", for_dig), ("Utvalt", utvalda))
         for k in lista if k.get("trailer")},
    )
    ut = {"utvalda": utvalda, "for_dig": for_dig, "hog_totalt": len(hog), "test": test, "styrning": styrning_for(mobil),
          "trailer_ljud": bool(mobil.get("trailer_ljud")), "hog_autostart": bool(mobil.get("hog_autostart"))}
    for namn in ("filmer", "serier", "snart_bio", "nya_serier"):
        ut[namn] = await _berika(db, user_id, sortera_bort_ovilja(rensa(listor.get(namn, [])), antal))
    ut["har_froer"] = listor["har_froer"]
    return ut




# ── Förvärmning: Utforska och trailers byggs i bakgrunden ─────────────────────
# När Hem öppnas (och sedan varje timme medan appen körs) byggs Utforska i bakgrunden, så att
# ett nytt Utvalt och en ny hög, och deras trailers, laddas ner innan jag går dit.

FORVARM_MIN_SEK = 20 * 60       # inte oftare än så här per användare
FORVARM_VARV_SEK = 60 * 60
_senast_byggd: dict[int, float] = {}
_forvarm_uppgifter: set = set()
_varv_igang = False


def forvarm(user_id: int) -> None:
    """Bygger Utforska i bakgrunden om det inte gjorts nyligen. Väntar inte."""
    global _varv_igang
    nu = time.monotonic()
    if nu - _senast_byggd.get(user_id, -1e9) >= FORVARM_MIN_SEK:
        _senast_byggd[user_id] = nu
        _starta(_forvarm_en(user_id))
    if not _varv_igang:
        _varv_igang = True
        _starta(_varv())


def _starta(coro) -> None:
    t = asyncio.create_task(coro)
    _forvarm_uppgifter.add(t)
    t.add_done_callback(_forvarm_uppgifter.discard)


async def _forvarm_en(user_id: int) -> None:
    from db import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            await _bygg_utforska(db, user_id)
    except Exception:  # noqa: BLE001 – bakgrunden får aldrig fälla appen
        logging.getLogger(__name__).exception("Förvärmningen av Utforska misslyckades")


async def _varv() -> None:
    while True:
        await asyncio.sleep(FORVARM_VARV_SEK)
        for uid in list(_senast_byggd):
            _senast_byggd[uid] = time.monotonic()
            await _forvarm_en(uid)


# ── Inte intresserad (U9) ────────────────────────────────────────────────────

MAX_EJ = 500


async def _installningar(db: AsyncSession, user_id: int):
    from models.users import UserSettings
    return (await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))).scalar_one_or_none()


def _ej_intresserad(settings) -> list[dict]:
    prefs = (settings.preferences or {}) if settings else {}
    return list((prefs.get("mobil") or {}).get("ej_intresserad") or [])


def _spara_ej(settings, lista: list[dict]) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    prefs = dict(settings.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    mobil["ej_intresserad"] = lista[-MAX_EJ:]
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")


class EjIn(BaseModel):
    typ: str = Field(..., pattern=r"^(film|serie)$")
    tmdb_id: int = Field(..., gt=0)
    genrer: list[int] = Field(default_factory=list, max_length=12)


@router.post("/ej-intresserad")
async def ej_intresserad(
    body: EjIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _installningar(db, current_user.id)
    if settings is None:
        raise HTTPException(status_code=404, detail="Inställningar saknas")
    n = nyckel_for(body.typ, body.tmdb_id)
    lista = [e for e in _ej_intresserad(settings) if e.get("nyckel") != n]
    lista.append({"nyckel": n, "genrer": body.genrer})
    _spara_ej(settings, lista)
    await db.commit()
    return {"ej_intresserad": True}


@router.delete("/ej-intresserad")
async def angra_ej_intresserad(
    typ: str = Query(..., pattern=r"^(film|serie)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _installningar(db, current_user.id)
    if settings is not None:
        n = nyckel_for(typ, tmdb_id)
        _spara_ej(settings, [e for e in _ej_intresserad(settings) if e.get("nyckel") != n])
        await db.commit()
    return {"ej_intresserad": False}


# ── Fas 3: svepen i högen som signaler ───────────────────────────────────────

def _signaler(settings) -> list[dict]:
    return list(_mobil_prefs(settings).get("fordig_signaler") or [])


def _spara_signaler(settings, lista: list[dict]) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    prefs = dict(settings.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    mobil["fordig_signaler"] = lista
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")


def _glom_listor(user_id: int) -> None:
    """Nya frön: TMDB-listorna byggs om vid nästa besök."""
    for k in [k for k in _cache if k[0] == user_id]:
        _cache.pop(k, None)


class SignalIn(BaseModel):
    typ: str = Field(..., pattern=r"^(film|serie)$")
    tmdb_id: int = Field(..., gt=0)
    handling: str = Field(..., pattern=r"^(begar|att_se|nej)$")
    titel: str = Field("", max_length=200)
    genrer: list[int] = Field(default_factory=list, max_length=12)


@router.post("/fordig/signal")
async def fordig_signal(
    body: SignalIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Ett svep i högen: Begär, Att se eller Nej tack (testläget skickar inga)."""
    settings = await _installningar(db, current_user.id)
    if settings is None:
        raise HTTPException(status_code=404, detail="Inställningar saknas")
    ny = {
        "nyckel": nyckel_for(body.typ, body.tmdb_id), "typ": body.typ, "tmdb_id": body.tmdb_id,
        "titel": body.titel, "handling": body.handling, "genrer": body.genrer,
        "tid": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _spara_signaler(settings, mobil_fordig.lagg_till_signal(_signaler(settings), ny))
    await db.commit()
    if body.handling != "nej":
        _glom_listor(current_user.id)
    return {"signal": True}


@router.delete("/fordig/signal")
async def angra_fordig_signal(
    typ: str = Query(..., pattern=r"^(film|serie)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings = await _installningar(db, current_user.id)
    if settings is not None:
        n = nyckel_for(typ, tmdb_id)
        fore = _signaler(settings)
        efter = [sg for sg in fore if sg.get("nyckel") != n]
        if len(efter) != len(fore):
            _spara_signaler(settings, efter)
            await db.commit()
            _glom_listor(current_user.id)
    return {"signal": False}


@router.post("/fordig/aterstall")
async def aterstall_fordig(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Tar bort Att se och Inte intresserad för allt som visats i högen (även testläget).
    Titlarna lades i högen bara om de inte redan fanns i Att se eller var bortvalda, så valen
    kommer härifrån. Begäranden till Radarr och Sonarr lämnas orörda."""
    settings = await _installningar(db, current_user.id)
    if settings is None:
        raise HTTPException(status_code=404, detail="Inställningar saknas")
    mobil = _mobil_prefs(settings)
    nycklar = set(mobil.get("fordig_visade") or [])
    nycklar |= {nyckel_for(k["typ"], k["tmdb_id"]) for k in (mobil.get("fordig") or {}).get("kort") or []}
    nycklar |= {nyckel_for(k["typ"], k["tmdb_id"]) for k in mobil.get("fordig_testhog") or []}
    ej = _ej_intresserad(settings)
    kvar = [e for e in ej if e.get("nyckel") not in nycklar]
    bortvalda = len(ej) - len(kvar)
    _spara_ej(settings, kvar)
    _spara_signaler(settings, [sg for sg in _signaler(settings) if sg.get("nyckel") not in nycklar])
    await db.commit()

    att_se = 0
    lista = await get_watchlist(db, current_user.id)
    if lista and nycklar:
        from routers.lists import remove_list_item
        rader = (await db.execute(
            select(ListItem.id, Media.tmdb_id, Media.media_type).join(Media, Media.id == ListItem.media_id).where(
                ListItem.list_id == lista.id, ListItem.season_number.is_(None),
            )
        )).all()
        for item_id, tmdb_id, mt in rader:
            typ = "film" if mt == MediaType.movie else "serie"
            if nyckel_for(typ, tmdb_id) in nycklar:
                await remove_list_item(lista.id, item_id, db=db, current_user=current_user)
                att_se += 1
    return {"att_se": att_se, "ej_intresserad": bortvalda}


# ── Sök och person ───────────────────────────────────────────────────────────

@router.get("/sok")
async def sok(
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
        raise HTTPException(status_code=502, detail="Sökningen mot TMDB misslyckades")
    titlar: list[dict] = []
    personer: list[dict] = []
    resultat = data.get("results", [])[:30]
    # Personer först bara när TMDB själv rankar en person högst (t.ex. "villeneuve").
    personer_forst = bool(resultat) and resultat[0].get("media_type") == "person"
    for r in resultat:
        if r.get("media_type") == "person":
            if not personer_forst and (r.get("popularity") or 0) < MIN_PERSON_POPULARITET:
                continue
            kand = [x.get("title") or x.get("name") for x in (r.get("known_for") or []) if x.get("title") or x.get("name")]
            personer.append({
                "id": r["id"],
                "namn": r.get("name") or "",
                "bild": r.get("profile_path"),
                "kand_for": kand[:3],
                "yrke": r.get("known_for_department"),
            })
        elif (k := kort_fran_tmdb(r)) is not None:
            k.pop("oversikt", None)
            titlar.append(k)
    await _berika(db, current_user.id, titlar)
    return {"titlar": titlar[:20], "personer": personer[:5 if personer_forst else 2], "personer_forst": personer_forst}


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
        raise HTTPException(status_code=404, detail="Personen hittades inte")
    cc = p.get("combined_credits") or {}
    # Roller där personen spelar sig själv (galor, dokumentärer om andra) räknas inte.
    roller = [c for c in (cc.get("cast") or []) if not re.match(r"^(self|himself|herself|themselves)\b", (c.get("character") or "").strip(), re.I)]
    roller += [c for c in (cc.get("crew") or []) if c.get("job") in ("Director", "Creator")]
    sedda: set[tuple[str, int]] = set()
    titlar: list[dict] = []
    for r in sorted(roller, key=lambda r: -(r.get("popularity") or 0)):
        k = kort_fran_tmdb(r)
        if not k or (k["typ"], k["tmdb_id"]) in sedda or not k["affisch"]:
            continue
        # Pratshower och galor där personen bara gästar tar över listan annars.
        if set(r.get("genre_ids") or []) & UTESLUTNA_GENRER:
            continue
        sedda.add((k["typ"], k["tmdb_id"]))
        k.pop("oversikt", None)
        titlar.append(k)
        if len(titlar) >= 40:
            break
    await _berika(db, current_user.id, titlar)
    return {
        "id": person_id,
        "namn": p.get("name") or "",
        "bild": p.get("profile_path"),
        "yrke": p.get("known_for_department"),
        "titlar": titlar,
    }


# ── Titelsidan ───────────────────────────────────────────────────────────────

def _bara_namn(lista, max_antal: int) -> list[str]:
    return [x.get("name") for x in (lista or [])[:max_antal] if x.get("name")]


async def _att_se_post(db: AsyncSession, user_id: int, media_id: int | None) -> dict:
    lista = await get_watchlist(db, user_id)
    if not lista:
        return {"list_id": None, "item_id": None}
    item_id = None
    if media_id:
        item_id = (await db.execute(
            select(ListItem.id).where(
                ListItem.list_id == lista.id, ListItem.media_id == media_id, ListItem.season_number.is_(None),
            ).limit(1)
        )).scalar_one_or_none()
    return {"list_id": lista.id, "item_id": item_id}


async def _sedda_avsnitt(db: AsyncSession, user_id: int, show_id: int) -> dict[int, set[int]]:
    ut: dict[int, set[int]] = {}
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
            ut.setdefault(sn, set()).add(en)
    return ut


async def _sasongsbetyg(db: AsyncSession, user_id: int, media_id: int | None) -> dict[int, float]:
    if not media_id:
        return {}
    return {
        sn: r for sn, r in (await db.execute(
            select(Rating.season_number, Rating.rating).where(
                Rating.user_id == user_id, Rating.media_id == media_id, Rating.season_number.isnot(None),
            )
        )).all()
    }


@router.get("/titel/{typ}/{tmdb_id}")
async def titel(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    if typ not in ("film", "serie"):
        raise HTTPException(status_code=400, detail="typ ska vara film eller serie")
    api_key = await external_ratings.resolve_api_key(db, current_user.id)

    if typ == "film":
        from routers.media import get_media_details
        d, ext = await asyncio.gather(
            get_media_details(type=MediaType.movie, tmdb_id=tmdb_id, db=db, current_user=current_user),
            _externa(api_key, "movie", tmdb_id),
        )
        media_id = d.get("id")
        if not media_id:
            media_id = (await db.execute(
                select(Media.id).where(Media.tmdb_id == tmdb_id, Media.media_type == MediaType.movie).limit(1)
            )).scalar_one_or_none()
        regi = [x.get("name") for x in (d.get("directors") or []) if x.get("name")]
        return {
            "typ": "film",
            "tmdb_id": tmdb_id,
            "media_id": media_id,
            "titel": d.get("title") or "",
            "originaltitel": d.get("original_title"),
            "ar": ar_av(d.get("release_date")),
            "datum": d.get("release_date"),
            "langd": d.get("runtime"),
            "genrer": d.get("genres") or [],
            "oversikt": d.get("overview") or "",
            "tagline": d.get("tagline"),
            "affisch": d.get("poster_path"),
            "bakgrund": d.get("backdrop_path"),
            "regi": regi,
            "skadespelare": _bara_namn(d.get("cast"), 6),
            "betyg": ext,
            "tmdb_betyg": d.get("tmdb_rating"),
            "mitt_betyg": d.get("user_rating"),
            "status": status_for({"collection_pct": d.get("collection_pct"), "in_library_collection": bool(d.get("library")),
                                  "is_monitored": d.get("is_monitored")}),
            "sett": bool(d.get("watched")),
            "senast_sett": d.get("last_watched_at"),
            "att_se": await _att_se_post(db, current_user.id, media_id),
            "imdb_id": d.get("imdb_id"),
        }

    from routers.shows import get_show
    d, ext = await asyncio.gather(
        get_show(series_tmdb_id=tmdb_id, db=db, current_user=current_user),
        _externa(api_key, "show", tmdb_id),
    )
    show_id = d.get("id")
    serie_media_id = (await db.execute(
        select(Media.id).where(Media.tmdb_id == tmdb_id, Media.media_type == MediaType.series).limit(1)
    )).scalar_one_or_none()
    sedda = await _sedda_avsnitt(db, current_user.id, show_id) if show_id else {}
    sasongsbetyg = await _sasongsbetyg(db, current_user.id, serie_media_id)
    idag = date.today().isoformat()
    sasonger = []
    for meta in sorted(d.get("seasons_meta") or [], key=lambda s: s.get("season_number") or 0):
        sn = meta.get("season_number")
        if not sn:
            continue
        avsnitt = []
        for e in (d.get("seasons") or {}).get(f"season_{sn}", []):
            en = e.get("episode_number")
            avsnitt.append({
                "nummer": en,
                "titel": e.get("title") or "",
                "datum": e.get("release_date"),
                "sant": bool(e.get("release_date") and e["release_date"] <= idag),
                "sett": en in sedda.get(sn, set()),
                "langd": e.get("runtime"),
            })
        states = d.get("season_states") or {}
        state = states.get(sn) or states.get(str(sn)) or {}
        sasonger.append({
            "nummer": sn,
            "namn": meta.get("name"),
            "ar": ar_av(meta.get("air_date")),
            "antal": meta.get("episode_count") or len(avsnitt),
            "sedda": len(sedda.get(sn, set())),
            "i_jellyfin": (state.get("collection_pct") or 0) > 0,
            "mitt_betyg": sasongsbetyg.get(sn),
            "avsnitt": avsnitt,
        })
    return {
        "typ": "serie",
        "tmdb_id": tmdb_id,
        "tvdb_id": d.get("tvdb_id"),
        "media_id": serie_media_id,
        "titel": d.get("title") or "",
        "originaltitel": d.get("original_title"),
        "ar": ar_av(d.get("first_air_date")),
        "ar_slut": ar_av(d.get("last_air_date")) if d.get("status") in ("Ended", "Canceled") else None,
        "pagar": d.get("status") in ("Returning Series", "In Production"),
        "genrer": d.get("genres") or [],
        "oversikt": d.get("overview") or "",
        "tagline": d.get("tagline"),
        "affisch": d.get("poster_path"),
        "bakgrund": d.get("backdrop_path"),
        "skapad_av": _bara_namn(d.get("created_by"), 3),
        "skadespelare": _bara_namn(d.get("cast"), 6),
        "betyg": ext,
        "tmdb_betyg": d.get("tmdb_rating"),
        "mitt_betyg": d.get("user_rating"),
        "status": status_for({"collection_pct": d.get("collection_pct"), "is_monitored": d.get("is_monitored")}),
        "sett": bool(d.get("watched")),
        "senast_sett": d.get("last_watched_at"),
        "sasonger": sasonger,
        "att_se": await _att_se_post(db, current_user.id, serie_media_id),
        "imdb_id": d.get("imdb_id"),
    }


# ── Mer på titelsidan (T6, T7) ───────────────────────────────────────────────

MAX_MER = 12


def regissorens_filmer(crew: list[dict], utom: int, max_antal: int = MAX_MER) -> list[dict]:
    """T7 "Mer av regissören": filmer personen regisserat, mest kända först."""
    sett_id: set[int] = set()
    ut = []
    for c in sorted(crew or [], key=lambda c: -(c.get("vote_count") or 0)):
        if c.get("job") != "Director" or c.get("id") in sett_id or c.get("id") == utom:
            continue
        if (c.get("vote_count") or 0) < 200 or not c.get("poster_path"):
            continue
        sett_id.add(c["id"])
        if (k := kort_fran_tmdb(c, "film")):
            ut.append(k)
        if len(ut) >= max_antal:
            break
    return ut


@router.get("/titel/{typ}/{tmdb_id}/mer")
async def titel_mer(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Trailer, liknande titlar och mer av regissören. Hämtas efter att sidan visats."""
    if typ not in ("film", "serie"):
        raise HTTPException(status_code=400, detail="typ ska vara film eller serie")
    from routers.media import get_user_tmdb_key
    api_key = await get_user_tmdb_key(db, current_user.id)
    lang = await get_user_metadata_language(db, current_user.id)
    kind = "movie" if typ == "film" else "tv"
    params = {"language": lang} if lang else None

    async def hamta(vag: str, p: dict | None = params) -> dict:
        try:
            return await tmdb._get(f"{tmdb.TMDB_BASE}/{vag}", headers=tmdb.get_headers(api_key), params=p) or {}
        except Exception:
            return {}

    videor, rek, credits = await asyncio.gather(
        hamta(f"{kind}/{tmdb_id}/videos", None),
        hamta(f"{kind}/{tmdb_id}/recommendations"),
        hamta(f"movie/{tmdb_id}/credits", None) if typ == "film" else asyncio.sleep(0, {}),
    )
    # Svensk trailer om den finns, annars den officiella.
    alla = videor.get("results") or []
    trailer = (tmdb.pick_trailer(alla, lang) if lang else None) or tmdb.pick_trailer(alla)

    liknande = [k for r in (rek.get("results") or []) if bra_forslag(r) and (k := kort_fran_tmdb(r, typ))][:MAX_MER]

    regissor = None
    direktorer = [c for c in (credits.get("crew") or []) if c.get("job") == "Director"]
    if direktorer:
        person = await hamta(f"person/{direktorer[0]['id']}/movie_credits")
        filmer = regissorens_filmer(person.get("crew") or [], tmdb_id)
        if filmer:
            regissor = {"namn": direktorer[0].get("name") or "", "id": direktorer[0]["id"],
                        "kort": await _berika(db, current_user.id, filmer)}

    # Trailern laddas ner direkt (före kön), så att den hinner bli en egen fil innan jag trycker.
    trailer_ut = None
    if trailer:
        from routers import mobil_trailerfil
        mobil_trailerfil.hamta_en(trailer["key"], f"Titelsidan · {trailer.get('name') or 'Trailer'}")
        trailer_ut = {"youtube": trailer["key"], "namn": trailer.get("name") or "Trailer",
                      **mobil_trailerfil.lage(trailer["key"])}

    return {
        "trailer": trailer_ut,
        "liknande": await _berika(db, current_user.id, liknande),
        "regissor": regissor,
    }


async def _externa_ra(api_key: str | None, media_type: str, tmdb_id: int) -> dict:
    """Alla källor för en titel, i en egen session så att anropen kan gå parallellt."""
    try:
        async with AsyncSessionLocal() as s:
            return await external_ratings.get_ratings(s, api_key, media_type, tmdb_id)
    except Exception:
        return {}


async def _externa(api_key: str | None, media_type: str, tmdb_id: int) -> dict | None:
    """T2 på titelsidan: väntar på MDBList (högst 4 s) i en egen session."""
    return externa_betyg(await _externa_ra(api_key, media_type, tmdb_id))


# ── Att se: lägg till och ta bort med typ och TMDB-id ────────────────────────

class AttSeIn(BaseModel):
    typ: str = Field(..., pattern=r"^(film|serie)$")
    tmdb_id: int = Field(..., gt=0)


@router.post("/att-se")
async def lagg_i_att_se(
    body: AttSeIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from core.native_watchlist import get_or_create_watchlist
    from routers.lists import ListItemAdd, add_list_item
    lista = await get_or_create_watchlist(db, current_user.id)
    await db.commit()
    mt = MediaType.movie if body.typ == "film" else MediaType.series
    try:
        await add_list_item(lista.id, ListItemAdd(tmdb_id=body.tmdb_id, media_type=mt), db=db, current_user=current_user)
    except HTTPException as e:
        if e.status_code != 409:  # redan i listan räknas som klart
            raise
    return {"att_se": True}


@router.delete("/att-se")
async def ta_bort_fran_att_se(
    typ: str = Query(..., pattern=r"^(film|serie)$"),
    tmdb_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    from routers.lists import remove_list_item
    lista = await get_watchlist(db, current_user.id)
    if lista:
        mt = MediaType.movie if typ == "film" else MediaType.series
        item_ids = (await db.execute(
            select(ListItem.id).join(Media, Media.id == ListItem.media_id).where(
                ListItem.list_id == lista.id, ListItem.season_number.is_(None),
                Media.tmdb_id == tmdb_id, Media.media_type == mt,
            )
        )).scalars().all()
        for item_id in item_ids:
            await remove_list_item(lista.id, item_id, db=db, current_user=current_user)
    return {"att_se": False}
