"""Scrob Mobile – For You as a stack to swipe through (U2).

The week's stack is saved in user_settings.preferences["mobile"]["for_you_stack"] so that it is
the same all week. Every card gets facts and themes from TMDB (no AI): source material, part of
a series, original language, runtime or number of seasons, Swedish genres and up to three themes
from TMDB's keywords, translated with our own glossary. Words missing from the list are not shown.
"""
from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timedelta, timezone

from core import tmdb
from core.mobile_i18n import MONTHS_EN, both, pick

# TMDB's genre ids for movies and series, in Swedish (shown in the app).
GENRE_NAMES_SV: dict[int, str] = {
    28: "Action", 12: "Äventyr", 16: "Animerat", 35: "Komedi", 80: "Kriminal", 99: "Dokumentär",
    18: "Drama", 10751: "Familj", 14: "Fantasy", 36: "Historia", 27: "Skräck", 10402: "Musik",
    9648: "Mysterium", 10749: "Romantik", 878: "Sci-fi", 10770: "Tv-film", 53: "Thriller",
    10752: "Krig", 37: "Western", 10759: "Action och äventyr", 10762: "Barn", 10763: "Nyheter",
    10764: "Reality", 10765: "Sci-fi och fantasy", 10766: "Såpa", 10767: "Pratprogram",
    10768: "Krig och politik",
}
# The same in English (TMDB's names, in sentence case).
GENRE_NAMES_EN: dict[int, str] = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
    18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music",
    9648: "Mystery", 10749: "Romance", 878: "Sci-fi", 10770: "TV movie", 53: "Thriller",
    10752: "War", 37: "Western", 10759: "Action and adventure", 10762: "Kids", 10763: "News",
    10764: "Reality", 10765: "Sci-fi and fantasy", 10766: "Soap", 10767: "Talk",
    10768: "War and politics",
}

# Original languages worth mentioning (everything except English).
LANGUAGES_SV: dict[str, str] = {
    "ko": "koreanska", "ja": "japanska", "fr": "franska", "es": "spanska", "de": "tyska",
    "it": "italienska", "sv": "svenska", "da": "danska", "no": "norska", "nb": "norska",
    "fi": "finska", "is": "isländska", "zh": "kinesiska", "cn": "kantonesiska", "hi": "hindi",
    "pt": "portugisiska", "ru": "ryska", "tr": "turkiska", "pl": "polska", "nl": "nederländska",
    "th": "thailändska", "ar": "arabiska", "he": "hebreiska", "fa": "persiska", "id": "indonesiska",
    "uk": "ukrainska", "cs": "tjeckiska", "hu": "ungerska", "el": "grekiska", "ro": "rumänska",
    "ta": "tamil", "te": "telugu", "ml": "malayalam", "tl": "tagalog", "vi": "vietnamesiska",
}
LANGUAGES_EN: dict[str, str] = {
    "ko": "Korean", "ja": "Japanese", "fr": "French", "es": "Spanish", "de": "German",
    "it": "Italian", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "nb": "Norwegian",
    "fi": "Finnish", "is": "Icelandic", "zh": "Chinese", "cn": "Cantonese", "hi": "Hindi",
    "pt": "Portuguese", "ru": "Russian", "tr": "Turkish", "pl": "Polish", "nl": "Dutch",
    "th": "Thai", "ar": "Arabic", "he": "Hebrew", "fa": "Persian", "id": "Indonesian",
    "uk": "Ukrainian", "cs": "Czech", "hu": "Hungarian", "el": "Greek", "ro": "Romanian",
    "ta": "Tamil", "te": "Telugu", "ml": "Malayalam", "tl": "Tagalog", "vi": "Vietnamese",
}

# Source material from the keywords. "roman" and the like get the author's name when there is one.
SOURCE_MATERIALS: dict[str, str] = {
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
SOURCE_MATERIALS_EN: dict[str, str] = {
    "roman": "novel", "ungdomsroman": "young adult novel", "novell": "short story", "tecknad serie": "comic",
    "grafisk roman": "graphic novel", "manga": "manga", "dataspel": "video game", "pjäs": "play",
    "självbiografi": "memoir", "barnbok": "children's book", "saga": "fairy tale",
}
TRUE_STORY = "based on true story"
WITH_AUTHOR = ("roman", "ungdomsroman", "novell", "barnbok")
AUTHOR_JOBS = ("Novel", "Book", "Author", "Original Story", "Short Story")

# TMDB keyword → Swedish theme. Only words that say something about mood, subject or setting.
THEMES_SV: dict[str, str] = {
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

# In English TMDB's keywords are shown as they are (the same selection as THEMES_SV), except these:
# proper nouns, acronyms and keywords that read better shorter. Keywords that become the same
# word are only shown once.
THEMES_EN: dict[str, str] = {
    "artificial intelligence (a.i.)": "AI", "outer space": "space", "world war ii": "World War II",
    "world war i": "World War I", "father son relationship": "father and son",
    "father daughter relationship": "father and daughter", "mother daughter relationship": "mother and daughter",
    "mother son relationship": "mother and son", "brother brother relationship": "brothers",
    "sister sister relationship": "sisters", "loss of loved one": "grief", "mars": "Mars",
    "new york city": "New York", "london, england": "London", "paris, france": "Paris",
    "los angeles, california": "Los Angeles", "tokyo, japan": "Tokyo", "ancient rome": "ancient Rome",
    "ancient greece": "ancient Greece", "feudal japan": "feudal Japan", "football (soccer)": "football",
    "lgbt": "LGBTQ", "gay theme": "LGBTQ", "christmas": "Christmas", "post-apocalyptic future": "post-apocalypse",
    "nonlinear timeline": "nonlinear storytelling",
}

MAX_THEMES = 3
MAX_FACTS = 2


def week_for(d: date) -> str:
    """ISO week, for example "2026-W50". The stack changes when the week changes."""
    year, w, _ = d.isocalendar()
    return f"{year}-W{w:02d}"


def genitive(name: str) -> str:
    """Swedish genitive: "Frank Herbert" → "Frank Herberts", "Charles Dickens" → "Charles Dickens"."""
    return name if name[-1:].lower() in ("s", "x", "z") else f"{name}s"


def possessive(name: str) -> str:
    """English possessive: "Frank Herbert" → "Frank Herbert's", "Charles Dickens" → "Charles Dickens'"."""
    return f"{name}'" if name[-1:].lower() == "s" else f"{name}'s"


def _keywords(details: dict) -> list[str]:
    k = details.get("keywords") or {}
    # Movies have "keywords", series have "results".
    return [str(x.get("name") or "").strip().lower() for x in (k.get("keywords") or k.get("results") or [])]


def _author(details: dict) -> str | None:
    for c in ((details.get("credits") or {}).get("crew") or []):
        if c.get("job") in AUTHOR_JOBS and c.get("name"):
            return c["name"]
    return None


def facts(details: dict, type_: str, parts: list[dict] | None = None, lang: str = "sv") -> list[str]:
    """Up to two short facts: source material, part of a series, original language."""
    out: list[str] = []
    words = _keywords(details)
    source = next((SOURCE_MATERIALS[w] for w in words if w in SOURCE_MATERIALS), None)
    if source:
        by = _author(details) if source in WITH_AUTHOR else None
        if lang == "en":
            source_en = SOURCE_MATERIALS_EN[source]
            out.append(f"Based on {possessive(by)} {source_en}" if by else f"Based on a {source_en}")
        elif by:
            out.append(f"Bygger på {genitive(by)} {source}")
        else:
            article = "ett" if source == "dataspel" else "en"
            out.append(f"Bygger på {article} {source}")
    elif TRUE_STORY in words:
        out.append(pick(lang, "Bygger på en sann historia", "Based on a true story"))

    if type_ == "movie" and parts and len(parts) > 1:
        ordered = sorted(parts, key=lambda p: (p.get("release_date") or "9999", p.get("id") or 0))
        nr = next((i for i, p in enumerate(ordered, 1) if p.get("id") == details.get("id")), None)
        if nr:
            out.append(pick(lang, f"Del {nr} av {len(ordered)}", f"Part {nr} of {len(ordered)}"))

    language = (LANGUAGES_EN if lang == "en" else LANGUAGES_SV).get(str(details.get("original_language") or ""))
    if language and len(out) < MAX_FACTS:
        out.append(pick(lang, f"På {language}", f"In {language}"))
    return out[:MAX_FACTS]


def themes(details: dict, lang: str = "sv") -> list[str]:
    """Up to three themes from the keywords, in Swedish (or English) and without duplicates."""
    out: list[str] = []
    for w in _keywords(details):
        t = THEMES_SV.get(w)
        if t and lang == "en":
            t = THEMES_EN.get(w, w)
        if t and t not in out:
            out.append(t)
        if len(out) >= MAX_THEMES:
            break
    return out


def extent(details: dict, type_: str, lang: str = "sv") -> str | None:
    """Runtime for movies ("2 h 46 min"), number of seasons for series."""
    if type_ == "movie":
        m = details.get("runtime") or 0
        if not m:
            return None
        return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"
    n = details.get("number_of_seasons") or 0
    if not n:
        return None
    if lang == "en":
        return f"{n} season" if n == 1 else f"{n} seasons"
    return f"{n} säsong" if n == 1 else f"{n} säsonger"


def genre_names(ids: list[int], max_count: int = 2, lang: str = "sv") -> list[str]:
    names = GENRE_NAMES_EN if lang == "en" else GENRE_NAMES_SV
    return [names[g] for g in ids if g in names][:max_count]


# ── TMDB language and trailer (also Featured in mobile_explore) ──────────────

def language_code(lang: str | None) -> str | None:
    """"sv-SE" → "sv"."""
    return (lang or "").split("-")[0].lower() or None


def tmdb_languages(lang: str | None) -> str:
    """The languages to ask TMDB for images and videos in: mine, English and language-less ("null")."""
    return ",".join(dict.fromkeys(x for x in (language_code(lang), "en", "null") if x))


def best_trailer(videos: list[dict], lang: str | None) -> dict | None:
    """The trailer in my language if there is one, otherwise the official one."""
    return tmdb.pick_trailer(videos, lang) or tmdb.pick_trailer(videos)


async def enrich_stack(api_key: str | None, lang: str | None, cards: list[dict]) -> None:
    """Adds extent, genre_names, facts, themes and trailer to the cards (once a week).
    The texts are saved in both languages ({"sv": ..., "en": ...}) and resolved when they are sent."""
    video_languages = tmdb_languages(lang)
    collections: dict[int, list[dict]] = {}

    async def collection(cid: int) -> list[dict]:
        if cid not in collections:
            try:
                d = await tmdb._get(f"{tmdb.TMDB_BASE}/collection/{cid}", headers=tmdb.get_headers(api_key))
                collections[cid] = (d or {}).get("parts") or []
            except Exception:
                collections[cid] = []
        return collections[cid]

    async def one(c: dict) -> None:
        kind = "movie" if c["type"] == "movie" else "tv"
        params = {"append_to_response": "keywords,credits,videos", "include_video_language": video_languages}
        if lang:
            params["language"] = lang
        try:
            d = await tmdb._get(f"{tmdb.TMDB_BASE}/{kind}/{c['tmdb_id']}", headers=tmdb.get_headers(api_key), params=params) or {}
        except Exception:
            d = {}
        parts = None
        if c["type"] == "movie" and (d.get("belongs_to_collection") or {}).get("id"):
            parts = await collection(d["belongs_to_collection"]["id"])
        trailer = best_trailer((d.get("videos") or {}).get("results") or [], lang)
        ids = [g.get("id") for g in (d.get("genres") or []) if isinstance(g.get("id"), int)] or c.get("genres") or []
        c.update({
            "extent": both(extent, d, c["type"]),
            "genre_names": both(genre_names, ids),
            "facts": both(facts, d, c["type"], parts),
            "themes": both(themes, d),
            "trailer": trailer["key"] if trailer else None,
        })

    await asyncio.gather(*(one(c) for c in cards))


def should_hide(c: dict) -> bool:
    """Out of the stack: what already exists, is requested, downloading, in the watchlist or watched."""
    return c.get("status") in ("jellyfin", "requested", "downloading") or bool(c.get("in_watchlist")) or bool(c.get("watched"))


# ── Settings for For You and Featured (phase 2) ──────────────────────────────

# Genres to choose from in Settings. Movies and series partly have different ids in TMDB,
# so each choice covers both. The display names are Swedish; GENRE_CHOICE_NAMES_EN has the English ones.
GENRE_CHOICES: dict[str, tuple[str, set[int]]] = {
    "action": ("Action", {28, 10759}),
    "adventure": ("Äventyr", {12, 10759}),
    "animation": ("Animerat", {16}),
    "comedy": ("Komedi", {35}),
    "crime": ("Kriminal", {80}),
    "documentary": ("Dokumentär", {99}),
    "drama": ("Drama", {18}),
    "family": ("Familj", {10751}),
    "fantasy": ("Fantasy", {14, 10765}),
    "history": ("Historia", {36}),
    "horror": ("Skräck", {27}),
    "music": ("Musik", {10402}),
    "mystery": ("Mysterium", {9648}),
    "romance": ("Romantik", {10749}),
    "scifi": ("Sci-fi", {878, 10765}),
    "thriller": ("Thriller", {53}),
    "war": ("Krig", {10752, 10768}),
    "western": ("Western", {37}),
}
GENRE_CHOICE_NAMES_EN: dict[str, str] = {
    "action": "Action", "adventure": "Adventure", "animation": "Animation", "comedy": "Comedy",
    "crime": "Crime", "documentary": "Documentary", "drama": "Drama", "family": "Family",
    "fantasy": "Fantasy", "history": "History", "horror": "Horror", "music": "Music",
    "mystery": "Mystery", "romance": "Romance", "scifi": "Sci-fi", "thriller": "Thriller",
    "war": "War", "western": "Western",
}


def genre_choice_name(g: str, lang: str = "sv") -> str:
    """The name of a genre choice in Settings."""
    return GENRE_CHOICE_NAMES_EN[g] if lang == "en" else GENRE_CHOICES[g][0]


FROM_YEARS = (None, 1990, 2000, 2010, 2020)
TYPES = ("both", "movie", "series")
FEATURED_CADENCES = ("day", "week")
FOR_YOU_DEFAULTS = {"liked": [], "avoided": [], "from_year": None, "type": "both", "featured_cadence": "day"}


def clean_prefs(v) -> dict:
    """Only known values; anything missing or wrong gets the default."""
    v = v if isinstance(v, dict) else {}
    liked = [g for g in GENRE_CHOICES if g in (v.get("liked") or [])]
    avoided = [g for g in GENRE_CHOICES if g in (v.get("avoided") or []) and g not in liked]
    return {
        "liked": liked,
        "avoided": avoided,
        "from_year": v.get("from_year") if v.get("from_year") in FROM_YEARS else None,
        "type": v.get("type") if v.get("type") in TYPES else "both",
        "featured_cadence": v.get("featured_cadence") if v.get("featured_cadence") in FEATURED_CADENCES else "day",
    }


def _genre_ids(choices: list[str]) -> set[int]:
    return set().union(*(GENRE_CHOICES[g][1] for g in choices)) if choices else set()


def matches(c: dict, prefs: dict) -> bool:
    """Whether a suggestion matches the settings: type, earliest year and genres to avoid."""
    if prefs["type"] != "both" and c.get("type") != prefs["type"]:
        return False
    if prefs["from_year"] and (c.get("year") or 0) < prefs["from_year"]:
        return False
    return not (set(c.get("genres") or []) & _genre_ids(prefs["avoided"]))


def liked_first(cards: list[dict], prefs: dict) -> list[dict]:
    """Suggestions in genres I like first, otherwise the same order."""
    ids = _genre_ids(prefs["liked"])
    if not ids:
        return cards
    return sorted(cards, key=lambda c: 0 if set(c.get("genres") or []) & ids else 1)


def period_for(cadence: str, d: date) -> str:
    """The key for the period a list applies to: day, ISO week or two ISO weeks."""
    if cadence == "day":
        return d.isoformat()
    year, w, _ = d.isocalendar()
    if cadence == "biweek":
        return f"{year}-W{w - (w - 1) % 2:02d}+"
    return f"{year}-W{w:02d}"


def next_change(cadence: str, d: date, lang: str = "sv") -> str:
    """When the next list arrives, as text: "i morgon", "på måndag" or "måndag 21 dec"
    (English: "tomorrow", "on Monday" or "Monday 21 Dec")."""
    if cadence == "day":
        return pick(lang, "i morgon", "tomorrow")
    left = 7 - d.weekday()  # until next Monday
    if cadence == "biweek":
        _, w, _ = d.isocalendar()
        if w % 2 == 1:  # the period started in an odd week and ends after next week
            left += 7
    if left <= 7:
        return pick(lang, "på måndag", "on Monday")
    m = d + timedelta(days=left)
    if lang == "en":
        return f"Monday {m.day} {MONTHS_EN[m.month - 1]}"
    months = ("jan", "feb", "mars", "april", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec")
    return f"måndag {m.day} {months[m.month - 1]}"


def prefs_key(prefs: dict) -> str:
    """If the settings change, the list is rebuilt."""
    return "|".join([",".join(prefs["liked"]), ",".join(prefs["avoided"]), str(prefs["from_year"] or ""), prefs["type"]])


# ── Phase 3: the swipes teach the stack my taste ─────────────────────────────
#
# Every swipe in the stack is saved as a signal (mobile.for_you_signals): Request weighs the
# most, Watchlist a little, No thanks pulls down. The signals give a taste per genre that fades
# over time (halved every HALF_LIFE_DAYS), and the titles I have requested or added to the
# watchlist become seeds of their own for suggestions. Newer titles get a head start, but a
# really good match can still come first.

SIGNAL_WEIGHT = {"request": 2.0, "watchlist": 1.0, "not_interested": -1.0}
HALF_LIFE_DAYS = 30
MAX_SIGNALS = 300
MAX_SIGNAL_SEEDS = 3
LIKED_BONUS = 2.0
TASTE_CAP = 2.0         # a genre's taste is kept within ±TASTE_CAP, however many swipes there are


def _time(s: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s.get("time")))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def signal_weight(s: dict, now: datetime) -> float:
    base = SIGNAL_WEIGHT.get(s.get("action"), 0.0)
    t = _time(s)
    if not base or t is None:
        return 0.0
    days = max(0.0, (now - t).total_seconds() / 86400)
    return base * 0.5 ** (days / HALF_LIFE_DAYS)


def genre_taste(signals: list[dict], now: datetime) -> dict[int, float]:
    """Taste per genre: the sum of the swipes' weights, softly capped to ±TASTE_CAP."""
    total: dict[int, float] = {}
    for s in signals or []:
        w = signal_weight(s, now)
        if not w:
            continue
        for g in s.get("genres") or []:
            total[g] = total.get(g, 0.0) + w
    return {g: TASTE_CAP * math.tanh(v / TASTE_CAP) for g, v in total.items()}


def recency(year: int | None, this_year: int) -> float:
    """Head start for newer titles: this year and last year most, then fading."""
    if not year:
        return 0.0
    if year >= this_year - 1:
        return 1.5
    if year >= this_year - 4:
        return 0.75
    if year >= this_year - 10:
        return 0.25
    return 0.0


def score(c: dict, taste: dict[int, float], prefs: dict, this_year: int) -> float:
    g = [x for x in (c.get("genres") or []) if isinstance(x, int)]
    taste_part = sum(taste.get(x, 0.0) for x in g) / math.sqrt(len(g)) if g else 0.0
    liked = LIKED_BONUS if set(g) & _genre_ids(prefs.get("liked") or []) else 0.0
    return liked + taste_part + recency(c.get("year"), this_year)


def sort_by_taste(cards: list[dict], signals: list[dict], prefs: dict, now: datetime) -> list[dict]:
    """Best first. Equal scores keep the order (which interleaves the seeds fairly)."""
    taste = genre_taste(signals, now)
    return sorted(cards, key=lambda c: -score(c, taste, prefs, now.year))


def add_signal(signals: list[dict], new: dict) -> list[dict]:
    """One swipe per title (the latest one counts), at most MAX_SIGNALS."""
    out = [s for s in signals or [] if s.get("key") != new["key"]]
    out.append(new)
    return out[-MAX_SIGNALS:]


def signal_seeds(signals: list[dict], count: int = MAX_SIGNAL_SEEDS) -> list[dict]:
    """The latest titles I requested or added to the watchlist, as seeds for new suggestions."""
    out: list[dict] = []
    seen: set[str] = set()
    for s in reversed(signals or []):
        if s.get("action") not in ("request", "watchlist") or s.get("key") in seen:
            continue
        if s.get("type") not in ("movie", "series") or not isinstance(s.get("tmdb_id"), int):
            continue
        seen.add(s["key"])
        out.append(s)
        if len(out) >= count:
            break
    return out
