"""Scrob Mobil – För dig som en hög att svepa igenom (U2).

Veckans hög sparas i user_settings.preferences["mobil"]["fordig"] så att den är densamma
hela veckan. Varje kort får fakta och teman från TMDB (ingen AI): förlaga, del i en serie,
originalspråk, längd eller antal säsonger, svenska genrer och upp till tre teman ur TMDB:s
nyckelord, översatta med en egen ordlista. Ord som saknas i listan visas inte.
"""
from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timedelta, timezone

from core import tmdb

# TMDB:s genre-id för filmer och serier, på svenska.
GENRER_SV: dict[int, str] = {
    28: "Action", 12: "Äventyr", 16: "Animerat", 35: "Komedi", 80: "Kriminal", 99: "Dokumentär",
    18: "Drama", 10751: "Familj", 14: "Fantasy", 36: "Historia", 27: "Skräck", 10402: "Musik",
    9648: "Mysterium", 10749: "Romantik", 878: "Sci-fi", 10770: "Tv-film", 53: "Thriller",
    10752: "Krig", 37: "Western", 10759: "Action och äventyr", 10762: "Barn", 10763: "Nyheter",
    10764: "Reality", 10765: "Sci-fi och fantasy", 10766: "Såpa", 10767: "Pratprogram",
    10768: "Krig och politik",
}

# Originalspråk som är värda att nämna (allt utom engelska).
SPRAK_SV: dict[str, str] = {
    "ko": "koreanska", "ja": "japanska", "fr": "franska", "es": "spanska", "de": "tyska",
    "it": "italienska", "sv": "svenska", "da": "danska", "no": "norska", "nb": "norska",
    "fi": "finska", "is": "isländska", "zh": "kinesiska", "cn": "kantonesiska", "hi": "hindi",
    "pt": "portugisiska", "ru": "ryska", "tr": "turkiska", "pl": "polska", "nl": "nederländska",
    "th": "thailändska", "ar": "arabiska", "he": "hebreiska", "fa": "persiska", "id": "indonesiska",
    "uk": "ukrainska", "cs": "tjeckiska", "hu": "ungerska", "el": "grekiska", "ro": "rumänska",
    "ta": "tamil", "te": "telugu", "ml": "malayalam", "tl": "tagalog", "vi": "vietnamesiska",
}

# Förlagor ur nyckelorden. "roman" och liknande får författarens namn när det finns.
FORLAGOR: dict[str, str] = {
    "based on novel or book": "roman",
    "based on young adult novel": "ungdomsroman",
    "based on short story": "novell",
    "based on comic": "tecknad serie",
    "based on graphic novel": "grafisk roman",
    "based on manga": "manga",
    "based on video game": "dataspel",
    "based on play or musical": "pjäs",
    "based on memoir or autobiography": "självbiografi",
    "based on children's book": "barnbok",
    "based on fairy tale": "saga",
}
SANN_HISTORIA = "based on true story"
MED_FORFATTARE = ("roman", "ungdomsroman", "novell", "barnbok")
FORFATTARJOBB = ("Novel", "Book", "Author", "Original Story", "Short Story")

# TMDB-nyckelord → svenskt tema. Bara ord som säger något om stämning, ämne eller miljö.
TEMAN_SV: dict[str, str] = {
    "dystopia": "dystopi", "time travel": "tidsresor", "time loop": "tidsloop", "superhero": "superhjältar",
    "revenge": "hämnd", "murder": "mord", "serial killer": "seriemördare", "friendship": "vänskap",
    "coming of age": "uppväxt", "post-apocalyptic future": "postapokalyps", "artificial intelligence (a.i.)": "AI",
    "robot": "robotar", "cyberpunk": "cyberpunk", "virtual reality": "virtuell verklighet",
    "space": "rymden", "outer space": "rymden", "space travel": "rymdresor", "alien": "utomjordingar",
    "alien invasion": "invasion från rymden", "parallel world": "parallella världar", "multiverse": "multiversum",
    "heist": "kupp", "biography": "biografi", "world war ii": "andra världskriget",
    "world war i": "första världskriget", "small town": "småstad", "family": "familj",
    "dysfunctional family": "trasig familj", "father son relationship": "far och son",
    "father daughter relationship": "far och dotter", "mother daughter relationship": "mor och dotter",
    "mother son relationship": "mor och son", "brother brother relationship": "bröder",
    "sister sister relationship": "systrar", "marriage": "äktenskap", "divorce": "skilsmässa",
    "grief": "sorg", "loss of loved one": "sorg", "police": "polis", "detective": "detektiv",
    "investigation": "utredning", "corruption": "korruption", "politics": "politik",
    "conspiracy": "konspiration", "espionage": "spioneri", "spy": "spioner", "mafia": "maffian",
    "gangster": "gangsters", "drug cartel": "knarkkartell", "drug dealer": "knarklangare",
    "prison": "fängelse", "escape": "flykt", "survival": "överlevnad", "zombie": "zombier",
    "vampire": "vampyrer", "werewolf": "varulvar", "witch": "häxor", "magic": "magi", "dragon": "drakar",
    "monster": "monster", "ghost": "spöken", "haunted house": "spökhus", "demon": "demoner",
    "possession": "besatthet", "supernatural": "övernaturligt", "mars": "Mars", "desert": "öken",
    "desert planet": "ökenplanet", "island": "ö", "ocean": "havet", "jungle": "djungel",
    "new york city": "New York", "london, england": "London", "paris, france": "Paris",
    "los angeles, california": "Los Angeles", "tokyo, japan": "Tokyo", "1920s": "1920-tal",
    "1930s": "1930-tal", "1940s": "1940-tal", "1950s": "1950-tal", "1960s": "1960-tal",
    "1970s": "1970-tal", "1980s": "1980-tal", "1990s": "1990-tal", "19th century": "1800-tal",
    "medieval": "medeltid", "ancient rome": "antikens Rom", "ancient greece": "antikens Grekland",
    "samurai": "samurajer", "feudal japan": "feodala Japan", "cowboy": "cowboys", "road trip": "bilresa",
    "car race": "bilrace", "sports": "sport", "boxing": "boxning", "football (soccer)": "fotboll",
    "basketball": "basket", "music": "musik", "musician": "musiker", "blues": "blues", "jazz": "jazz",
    "hip-hop": "hiphop", "dance": "dans", "cooking": "matlagning", "chef": "kockar",
    "restaurant": "restaurang", "workplace": "arbetsplats", "office": "kontor", "corporation": "storföretag",
    "satire": "satir", "dark comedy": "svart komedi", "mockumentary": "mockumentär", "parody": "parodi",
    "lgbt": "hbtq", "gay theme": "hbtq", "immigration": "invandring", "racism": "rasism", "slavery": "slaveri",
    "civil war": "inbördeskrig", "war": "krig", "soldier": "soldater", "military": "militär",
    "terrorism": "terrorism", "hostage": "gisslan", "kidnapping": "kidnappning", "assassin": "lönnmördare",
    "hitman": "torpeder", "martial arts": "kampsport", "kung fu": "kung fu", "pirate": "pirater",
    "treasure hunt": "skattjakt", "expedition": "expedition", "mountain": "berg", "nature": "natur",
    "dog": "hundar", "shark": "hajar", "dinosaur": "dinosaurier", "natural disaster": "naturkatastrof",
    "pandemic": "pandemi", "cult": "sekt", "religion": "religion", "mental illness": "psykisk ohälsa",
    "memory": "minnen", "amnesia": "minnesförlust", "identity": "identitet", "twist ending": "twist i slutet",
    "nonlinear timeline": "icke-linjärt berättat", "found footage": "found footage", "anthology": "antologi",
    "teenager": "tonåringar", "childhood": "barndom", "university": "universitet", "journalism": "journalistik",
    "lawyer": "advokater", "courtroom": "rättegång", "hospital": "sjukhus", "doctor": "läkare",
    "king": "kungar", "queen": "drottningar", "royalty": "kungligheter", "betrayal": "svek",
    "rivalry": "rivalitet", "competition": "tävling", "video game": "tv-spel", "gambling": "spel om pengar",
    "class differences": "klasskillnader", "power struggle": "maktkamp", "prophecy": "profetia",
    "rebellion": "uppror", "empire": "imperium", "chosen one": "den utvalde", "afterlife": "livet efter döden",
    "loneliness": "ensamhet", "first love": "första kärleken", "love triangle": "triangeldrama",
    "missing person": "försvunnen person", "small business": "småföretag", "wedding": "bröllop",
    "christmas": "jul", "holiday": "semester", "summer": "sommar", "winter": "vinter", "snow": "snö",
}

MAX_TEMAN = 3
MAX_FAKTA = 2


def vecka_for(d: date) -> str:
    """ISO-vecka, till exempel "2026-W50". Högen byts när veckan byts."""
    ar, v, _ = d.isocalendar()
    return f"{ar}-W{v:02d}"


def genitiv(namn: str) -> str:
    """Svensk genitiv: "Frank Herbert" → "Frank Herberts", "Charles Dickens" → "Charles Dickens"."""
    return namn if namn[-1:].lower() in ("s", "x", "z") else f"{namn}s"


def _nyckelord(detaljer: dict) -> list[str]:
    k = detaljer.get("keywords") or {}
    # Filmer har "keywords", serier har "results".
    return [str(x.get("name") or "").strip().lower() for x in (k.get("keywords") or k.get("results") or [])]


def _forfattare(detaljer: dict) -> str | None:
    for c in ((detaljer.get("credits") or {}).get("crew") or []):
        if c.get("job") in FORFATTARJOBB and c.get("name"):
            return c["name"]
    return None


def fakta(detaljer: dict, typ: str, delar: list[dict] | None = None) -> list[str]:
    """Upp till två korta fakta: förlaga, del i en serie, originalspråk."""
    ut: list[str] = []
    ord_ = _nyckelord(detaljer)
    forlaga = next((FORLAGOR[o] for o in ord_ if o in FORLAGOR), None)
    if forlaga:
        av = _forfattare(detaljer) if forlaga in MED_FORFATTARE else None
        if av:
            ut.append(f"Bygger på {genitiv(av)} {forlaga}")
        else:
            artikel = "ett" if forlaga == "dataspel" else "en"
            ut.append(f"Bygger på {artikel} {forlaga}")
    elif SANN_HISTORIA in ord_:
        ut.append("Bygger på en sann historia")

    if typ == "film" and delar and len(delar) > 1:
        ordning = sorted(delar, key=lambda p: (p.get("release_date") or "9999", p.get("id") or 0))
        nr = next((i for i, p in enumerate(ordning, 1) if p.get("id") == detaljer.get("id")), None)
        if nr:
            ut.append(f"Del {nr} av {len(ordning)}")

    sprak = SPRAK_SV.get(str(detaljer.get("original_language") or ""))
    if sprak and len(ut) < MAX_FAKTA:
        ut.append(f"På {sprak}")
    return ut[:MAX_FAKTA]


def teman(detaljer: dict) -> list[str]:
    """Upp till tre teman ur nyckelorden, på svenska och utan dubbletter."""
    ut: list[str] = []
    for o in _nyckelord(detaljer):
        t = TEMAN_SV.get(o)
        if t and t not in ut:
            ut.append(t)
        if len(ut) >= MAX_TEMAN:
            break
    return ut


def omfang(detaljer: dict, typ: str) -> str | None:
    """Längd för filmer ("2 h 46 min"), antal säsonger för serier."""
    if typ == "film":
        m = detaljer.get("runtime") or 0
        if not m:
            return None
        return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"
    n = detaljer.get("number_of_seasons") or 0
    if not n:
        return None
    return f"{n} säsong" if n == 1 else f"{n} säsonger"


def genrer_text(ids: list[int], max_antal: int = 2) -> list[str]:
    return [GENRER_SV[g] for g in ids if g in GENRER_SV][:max_antal]


# ── TMDB-språk och trailer (även Utvalt i mobil_utforska) ────────────────────

def sprakkod(lang: str | None) -> str | None:
    """"sv-SE" → "sv"."""
    return (lang or "").split("-")[0].lower() or None


def tmdb_sprak(lang: str | None) -> str:
    """Språken att be TMDB om bilder och videor på: mitt, engelska och språklösa ("null")."""
    return ",".join(dict.fromkeys(x for x in (sprakkod(lang), "en", "null") if x))


def basta_trailer(videor: list[dict], lang: str | None) -> dict | None:
    """Trailern på mitt språk om den finns, annars den officiella."""
    return tmdb.pick_trailer(videor, lang) or tmdb.pick_trailer(videor)


async def berika_hog(api_key: str | None, lang: str | None, kort: list[dict]) -> None:
    """Lägger till omfang, genrer_text, fakta, teman och trailer på korten (en gång per vecka)."""
    videosprak = tmdb_sprak(lang)
    samlingar: dict[int, list[dict]] = {}

    async def samling(sid: int) -> list[dict]:
        if sid not in samlingar:
            try:
                d = await tmdb._get(f"{tmdb.TMDB_BASE}/collection/{sid}", headers=tmdb.get_headers(api_key))
                samlingar[sid] = (d or {}).get("parts") or []
            except Exception:
                samlingar[sid] = []
        return samlingar[sid]

    async def en(k: dict) -> None:
        kind = "movie" if k["typ"] == "film" else "tv"
        params = {"append_to_response": "keywords,credits,videos", "include_video_language": videosprak}
        if lang:
            params["language"] = lang
        try:
            d = await tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{k['tmdb_id']}", headers=tmdb.get_headers(api_key), params=params) or {}
        except Exception:
            d = {}
        delar = None
        if k["typ"] == "film" and (d.get("belongs_to_collection") or {}).get("id"):
            delar = await samling(d["belongs_to_collection"]["id"])
        trailer = basta_trailer((d.get("videos") or {}).get("results") or [], lang)
        ids =[g.get("id") for g in (d.get("genres") or []) if isinstance(g.get("id"), int)] or k.get("genrer") or []
        k.update({
            "omfang": omfang(d, k["typ"]),
            "genrer_text": genrer_text(ids),
            "fakta": fakta(d, k["typ"], delar),
            "teman": teman(d),
            "trailer": trailer["key"] if trailer else None,
        })

    await asyncio.gather(*(en(k) for k in kort))


def ska_doljas(k: dict) -> bool:
    """Ur högen: det som redan finns, är begärt, laddas ner, ligger i Att se eller är sett."""
    return k.get("status") in ("jellyfin", "begard", "hamtas") or bool(k.get("att_se")) or bool(k.get("sett"))


# ── Inställningar för För dig och Utvalt (fas 2) ─────────────────────────────

# Genrer att välja bland i inställningarna. Filmer och serier har delvis olika id i TMDB,
# så varje val täcker båda.
GENRE_VAL: dict[str, tuple[str, set[int]]] = {
    "action": ("Action", {28, 10759}),
    "aventyr": ("Äventyr", {12, 10759}),
    "animerat": ("Animerat", {16}),
    "komedi": ("Komedi", {35}),
    "kriminal": ("Kriminal", {80}),
    "dokumentar": ("Dokumentär", {99}),
    "drama": ("Drama", {18}),
    "familj": ("Familj", {10751}),
    "fantasy": ("Fantasy", {14, 10765}),
    "historia": ("Historia", {36}),
    "skrack": ("Skräck", {27}),
    "musik": ("Musik", {10402}),
    "mysterium": ("Mysterium", {9648}),
    "romantik": ("Romantik", {10749}),
    "scifi": ("Sci-fi", {878, 10765}),
    "thriller": ("Thriller", {53}),
    "krig": ("Krig", {10752, 10768}),
    "western": ("Western", {37}),
}
FRAN_AR = (None, 1990, 2000, 2010, 2020)
TYPER = ("bada", "film", "serie")
UTVALT_TAKT = ("dag", "vecka")
FORDIG_STD = {"gillar": [], "undvik": [], "fran_ar": None, "typ": "bada", "utvalt_takt": "dag"}


def rensa_val(v) -> dict:
    """Bara kända värden; det som saknas eller är fel får standardvärdet."""
    v = v if isinstance(v, dict) else {}
    gillar = [g for g in GENRE_VAL if g in (v.get("gillar") or [])]
    undvik = [g for g in GENRE_VAL if g in (v.get("undvik") or []) and g not in gillar]
    return {
        "gillar": gillar,
        "undvik": undvik,
        "fran_ar": v.get("fran_ar") if v.get("fran_ar") in FRAN_AR else None,
        "typ": v.get("typ") if v.get("typ") in TYPER else "bada",
        "utvalt_takt": v.get("utvalt_takt") if v.get("utvalt_takt") in UTVALT_TAKT else "dag",
    }


def _genre_ids(val: list[str]) -> set[int]:
    return set().union(*(GENRE_VAL[g][1] for g in val)) if val else set()


def passar(k: dict, val: dict) -> bool:
    """Om ett förslag passar inställningarna: typ, tidigaste år och genrer att undvika."""
    if val["typ"] != "bada" and k.get("typ") != val["typ"]:
        return False
    if val["fran_ar"] and (k.get("ar") or 0) < val["fran_ar"]:
        return False
    return not (set(k.get("genrer") or []) & _genre_ids(val["undvik"]))


def gillade_forst(kort: list[dict], val: dict) -> list[dict]:
    """Förslag i genrer jag gillar först, annars samma ordning."""
    ids = _genre_ids(val["gillar"])
    if not ids:
        return kort
    return sorted(kort, key=lambda k: 0 if set(k.get("genrer") or []) & ids else 1)


def period_for(takt: str, d: date) -> str:
    """Nyckeln för perioden en lista gäller: dag, ISO-vecka eller två ISO-veckor."""
    if takt == "dag":
        return d.isoformat()
    ar, v, _ = d.isocalendar()
    if takt == "tvavecka":
        return f"{ar}-W{v - (v - 1) % 2:02d}+"
    return f"{ar}-W{v:02d}"


def nasta_byte(takt: str, d: date) -> str:
    """När nästa lista kommer, som text: "i morgon", "på måndag" eller "måndag 21 dec"."""
    if takt == "dag":
        return "i morgon"
    kvar = 7 - d.weekday()  # till nästa måndag
    if takt == "tvavecka":
        _, v, _ = d.isocalendar()
        if v % 2 == 1:  # perioden började en udda vecka och slutar efter nästa vecka
            kvar += 7
    if kvar <= 7:
        return "på måndag"
    m = d + timedelta(days=kvar)
    manader = ("jan", "feb", "mars", "april", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec")
    return f"måndag {m.day} {manader[m.month - 1]}"


def val_nyckel(val: dict) -> str:
    """Ändras inställningarna görs listan om."""
    return "|".join([",".join(val["gillar"]), ",".join(val["undvik"]), str(val["fran_ar"] or ""), val["typ"]])


# ── Fas 3: svepen lär högen min smak ─────────────────────────────────────────
#
# Varje svep i högen sparas som en signal (mobil.fordig_signaler): Begär väger mest, Att se
# lite, Nej tack drar ner. Signalerna ger en smak per genre som avtar med tiden (halveras på
# HALVERING_DAGAR), och titlarna jag begärt eller lagt i Att se blir egna frön till förslag.
# Nyare titlar får ett försprång, men en riktigt bra matchning kan gå före ändå.

SIGNAL_VIKT = {"begar": 2.0, "att_se": 1.0, "nej": -1.0}
HALVERING_DAGAR = 30
MAX_SIGNALER = 300
MAX_SIGNALFROER = 3
GILLAD_BONUS = 2.0
SMAK_TAK = 2.0          # en genres smak hålls inom ±SMAK_TAK, hur många svep det än blir


def _tid(s: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s.get("tid")))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def signal_vikt(s: dict, nu: datetime) -> float:
    bas = SIGNAL_VIKT.get(s.get("handling"), 0.0)
    t = _tid(s)
    if not bas or t is None:
        return 0.0
    dagar = max(0.0, (nu - t).total_seconds() / 86400)
    return bas * 0.5 ** (dagar / HALVERING_DAGAR)


def genre_smak(signaler: list[dict], nu: datetime) -> dict[int, float]:
    """Smak per genre: summan av svepens vikt, mjukt begränsad till ±SMAK_TAK."""
    summa: dict[int, float] = {}
    for s in signaler or []:
        v = signal_vikt(s, nu)
        if not v:
            continue
        for g in s.get("genrer") or []:
            summa[g] = summa.get(g, 0.0) + v
    return {g: SMAK_TAK * math.tanh(v / SMAK_TAK) for g, v in summa.items()}


def nyhet(ar: int | None, i_ar: int) -> float:
    """Försprång för nyare titlar: i år och i fjol mest, sedan avtagande."""
    if not ar:
        return 0.0
    if ar >= i_ar - 1:
        return 1.5
    if ar >= i_ar - 4:
        return 0.75
    if ar >= i_ar - 10:
        return 0.25
    return 0.0


def poang(k: dict, smak: dict[int, float], val: dict, i_ar: int) -> float:
    g = [x for x in (k.get("genrer") or []) if isinstance(x, int)]
    smak_del = sum(smak.get(x, 0.0) for x in g) / math.sqrt(len(g)) if g else 0.0
    gillad = GILLAD_BONUS if set(g) & _genre_ids(val.get("gillar") or []) else 0.0
    return gillad + smak_del + nyhet(k.get("ar"), i_ar)


def sortera_efter_smak(kort: list[dict], signaler: list[dict], val: dict, nu: datetime) -> list[dict]:
    """Bäst först. Lika poäng behåller ordningen (som blandar fröna rättvist)."""
    smak = genre_smak(signaler, nu)
    return sorted(kort, key=lambda k: -poang(k, smak, val, nu.year))


def lagg_till_signal(signaler: list[dict], ny: dict) -> list[dict]:
    """Ett svep per titel (det senaste gäller), högst MAX_SIGNALER."""
    ut = [s for s in signaler or [] if s.get("nyckel") != ny["nyckel"]]
    ut.append(ny)
    return ut[-MAX_SIGNALER:]


def signal_froer(signaler: list[dict], antal: int = MAX_SIGNALFROER) -> list[dict]:
    """De senaste titlarna jag begärt eller lagt i Att se, som frön till nya förslag."""
    ut: list[dict] = []
    sedda: set[str] = set()
    for s in reversed(signaler or []):
        if s.get("handling") not in ("begar", "att_se") or s.get("nyckel") in sedda:
            continue
        if s.get("typ") not in ("film", "serie") or not isinstance(s.get("tmdb_id"), int):
            continue
        sedda.add(s["nyckel"])
        ut.append(s)
        if len(ut) >= antal:
            break
    return ut
