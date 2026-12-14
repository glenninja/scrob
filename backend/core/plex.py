import asyncio
import json
import logging
import re
import httpx
from typing import Optional, List, Dict

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(120.0)

async def _get(url: str, token: str, params: Optional[Dict] = None) -> Dict:
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        headers = {
            "X-Plex-Token": token,
            "Accept": "application/json"
        }
        res = await client.get(url, headers=headers, params=params)
        res.raise_for_status()
        try:
            return res.json()
        except UnicodeDecodeError:
            # Some Plex Media Server setups emit a genuinely non-UTF-8 byte
            # somewhere in a scraped field (title/summary/etc, likely a
            # mis-transcoded legacy agent result) despite claiming a JSON
            # response - one bad byte anywhere in the payload used to fail
            # decoding of the *entire* response, taking the whole request
            # (e.g. an entire page of watch history) down with it (#388).
            # Decode leniently instead: a mangled character in that one field
            # beats losing every item the response actually carried.
            logger.warning("Plex response from %s was not valid UTF-8 - decoding leniently", url)
            return json.loads(res.content.decode("utf-8", errors="replace"))


# Plex exposes a source id in a Guid two ways:
#   * the plain scheme - "tmdb://123", or the legacy agent form
#     "com.plexapp.agents.themoviedb://123/1/1"
#   * the HAMA / Absolute Series Scanner agent, which packs the real source
#     behind its own scheme: "com.plexapp.agents.hama://tvdb-73762/1/1"
#     (and "tvdb2-", "tvdb3-" ... for TheTVDB's alternate episode orders).
# Anchoring each alternative on the "://" boundary keeps a stray "tmdb-123"
# elsewhere in the string from being read as an id, and \d+ stops at the
# season/episode path and any "?lang=" suffix on its own.
_TMDB_GUID_RE = re.compile(r"(?:tmdb|themoviedb)://(\d+)|://tmdb-(\d+)")
_TVDB_GUID_RE = re.compile(r"tvdb://(\d+)|://tvdb[2-9]?-(\d+)")
_IMDB_GUID_RE = re.compile(r"imdb://(tt\d+)|://imdb-(tt\d+)")


def _first_guid_match(guids: List[Dict], pattern: "re.Pattern[str]") -> Optional[str]:
    for guid in guids or []:
        match = pattern.search(guid.get("id", "") or "")
        if match:
            return next((g for g in match.groups() if g), None)
    return None


def extract_tmdb_id(guids: List[Dict]) -> Optional[int]:
    raw = _first_guid_match(guids, _TMDB_GUID_RE)
    return int(raw) if raw is not None else None


def extract_quality(media_list: List[Dict]) -> Dict:
    if not media_list:
        return {}
    
    # Plex usually has multiple 'Media' objects for different versions, we take the first
    m = media_list[0]
    h = m.get("height", 0)
    w = m.get("width", 0)

    # Prefer Plex's own videoResolution label (e.g. "1080", "720", "4k") when available.
    plex_res = str(m.get("videoResolution", "")).lower()
    if plex_res in ("4k", "2160"):
        resolution = "4K"
    elif plex_res == "1080":
        resolution = "1080p"
    elif plex_res == "720":
        resolution = "720p"
    elif plex_res in ("480", "sd"):
        resolution = "480p"
    elif plex_res:
        resolution = f"{plex_res}p"
    else:
        # Fallback using both width and height so cinemascope encodes like
        # 1920x800 (2.40:1) are not misclassified — width is the reliable dimension.
        if w >= 3200 or h >= 2000:
            resolution = "4K"
        elif w >= 1700 or h >= 800:
            resolution = "1080p"
        elif w >= 1100 or h >= 540:
            resolution = "720p"
        else:
            resolution = f"{h}p"

    quality = {
        "resolution": resolution,
        "video_codec": m.get("videoCodec"),
        "audio_codec": m.get("audioCodec"),
        "audio_channels": f"{m.get('audioChannels', 0)}.0" if m.get("audioChannels") else None,
        "audio_languages": [],
        "subtitle_languages": [],
    }
    
    # Plex JSON doesn't always have deep stream info in the list view, 
    # but we can try to extract from the first Part
    parts = m.get("Part", [])
    if parts:
        p = parts[0]
        quality["file_path"] = p.get("file")
        
        # Extract languages from streams if available
        streams = p.get("Stream", [])
        for s in streams:
            stream_type = s.get("streamType")
            # Plex uses language (e.g. "English") or languageCode (e.g. "en") or languageTag (e.g. "en")
            lang = s.get("languageTag") or s.get("languageCode") or s.get("language")
            
            if not lang:
                continue
                
            if stream_type == 2: # Audio
                if lang not in quality["audio_languages"]:
                    quality["audio_languages"].append(lang)
            elif stream_type == 3: # Subtitle
                if lang not in quality["subtitle_languages"]:
                    quality["subtitle_languages"].append(lang)
        
    return quality

async def get_item(url: str, token: str, rating_key: str) -> Optional[Dict]:
    """Fetch full metadata for a single item by ratingKey, including Media/Part/Stream detail."""
    try:
        data = await _get(
            f"{url.rstrip('/')}/library/metadata/{rating_key}",
            token,
            params={"includeGuids": 1},
        )
        items = data.get("MediaContainer", {}).get("Metadata", [])
        return items[0] if items else None
    except Exception:
        return None


# Plex has no working "find by external id" filter: /library/all?guid=tmdb://...
# matches nothing on the modern agents (their own guid is plex://...), and
# grandparentGuid / parentIndex are not queryable fields at all - parentIndex
# makes the server answer HTTP 500 ("Invalid field for column"). Resolve items
# through a tmdb_id -> ratingKey index of the libraries instead, built once and
# reused for a few minutes so a full push is not one library scan per item.
_INDEX_TTL = 300.0
_index_cache: Dict[str, tuple] = {}
_index_locks: Dict[str, asyncio.Lock] = {}


async def validate_connection(url: str, token: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0), follow_redirects=False) as client:
            headers = {
                "X-Plex-Token": token,
                "Accept": "application/json"
            }
            # Simple endpoint to check connection
            r = await client.get(f"{url.rstrip('/')}/", headers=headers)
            return r.status_code == 200
    except Exception:
        return False

async def get_libraries(url: str, token: str) -> List[Dict]:
    data = await _get(f"{url.rstrip('/')}/library/sections", token)
    return data.get("MediaContainer", {}).get("Directory", [])

async def _get_library_items_paginated(url: str, token: str, section_id: str, params: Dict) -> List[Dict]:
    """Fetch every item in a library section, paging with X-Plex-Container-
    Start/-Size the same way get_watchlist/get_plex_history already do.

    A single unpaginated request for a whole section used to time out on a
    large TV library (tens of thousands of episodes in one response, #441) -
    movies libraries are usually small enough that this went unnoticed. A
    fixed page size keeps each request's latency predictable regardless of
    how large the library grows.
    """
    page_size = 1000
    items: List[Dict] = []
    start = 0
    while True:
        data = await _get(
            f"{url.rstrip('/')}/library/sections/{section_id}/all",
            token,
            params={**params, "X-Plex-Container-Start": start, "X-Plex-Container-Size": page_size},
        )
        container = data.get("MediaContainer", {})
        batch = container.get("Metadata", [])
        items.extend(batch)
        total = container.get("totalSize", 0) or len(items)
        start += len(batch)
        if not batch or start >= total:
            break
    return items


async def get_movies(url: str, token: str, section_id: str) -> List[Dict]:
    return await _get_library_items_paginated(url, token, section_id, {"includeGuids": 1})

async def get_shows(url: str, token: str, section_id: str) -> List[Dict]:
    return await _get_library_items_paginated(url, token, section_id, {"includeGuids": 1})


async def get_episodes(url: str, token: str, section_id: str) -> List[Dict]:
    return await _get_library_items_paginated(url, token, section_id, {"type": 4, "includeGuids": 1})


METADATA_BASE = "https://metadata.provider.plex.tv"
DISCOVER_BASE = "https://discover.provider.plex.tv"
PLEX_TV_BASE  = "https://plex.tv"
APP_AUTH_BASE = "https://app.plex.tv/auth"
COMMUNITY_BASE = "https://community.plex.tv"


# ── plex.tv account auth (PIN / "Login with Plex") ─────────────────────────────


_CLOUD_HEADERS = {
    "Accept": "application/json",
    "X-Plex-Product": "Scrob",
    "X-Plex-Client-Identifier": "scrob-watchlist",
}


_RESOLVE_CANDIDATE_CHECK_LIMIT = 10


async def get_watchlist(token: str) -> List[Dict]:
    """Fetch all items from the user's Plex watchlist via the Plex Discover API."""
    items: List[Dict] = []
    start = 0
    url = f"{DISCOVER_BASE}/library/sections/watchlist/all"
    while True:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            res = await client.get(
                url,
                headers={"X-Plex-Token": token, "Accept": "application/json"},
                params={"X-Plex-Token": token, "X-Plex-Container-Start": start, "includeGuids": 1},
            )
            res.raise_for_status()
            data = res.json()
        container = data.get("MediaContainer", {})
        batch = container.get("Metadata", [])
        items.extend(batch)
        total = container.get("totalSize", 0) or len(items)
        start += len(batch)
        if not batch or start >= total:
            break
    return items


PUSH_TIMEOUT = httpx.Timeout(15.0)

async def mark_watched(url: str, token: str, rating_key: str, client: httpx.AsyncClient | None = None) -> bool:
    """Scrobble a media item as watched on Plex."""
    headers = {"X-Plex-Token": token, "Accept": "application/json"}
    params = {"key": rating_key, "identifier": "com.plexapp.plugins.library"}
    try:
        if client:
            r = await client.get(f"{url.rstrip('/')}/:/scrobble", headers=headers, params=params)
            return r.status_code < 400
        async with httpx.AsyncClient(timeout=PUSH_TIMEOUT, follow_redirects=False) as c:
            r = await c.get(f"{url.rstrip('/')}/:/scrobble", headers=headers, params=params)
            return r.status_code < 400
    except Exception:
        return False


