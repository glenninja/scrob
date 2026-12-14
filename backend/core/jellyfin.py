import asyncio
import re
import httpx
from datetime import datetime
from typing import Optional, Dict

TIMEOUT = httpx.Timeout(120.0)  # 120 second timeout
# A page of a large library can take Jellyfin longer than the timeout to build
# (episodes with MediaStreams especially), and one lost page used to fail the
# whole pull (#533). Pages are kept small and a timed-out page is retried.
PAGE_SIZE = 100
TIMEOUT_RETRIES = 2

_TMDB_PROVIDER_PATH_RE = re.compile(r"/(?:movie|tv)/(\d+)")


def get_jellyfin_tmdb_id(provider_ids: dict) -> int | None:
    tid = provider_ids.get("Tmdb") or provider_ids.get("tmdb")
    if not tid:
        return None
    tid = str(tid)
    if tid.isdigit():
        return int(tid)
    # Some Emby TMDB metadata plugins encode an episode's provider id as a
    # relative path to its parent show/movie (e.g. "../tv/203124/season/1/episode/1")
    # instead of a plain numeric id (see GitHub #125) - pull the id out of that
    # instead of crashing the whole sync on int().
    m = _TMDB_PROVIDER_PATH_RE.search(tid)
    if m:
        return int(m.group(1))
    return None


def get_jellyfin_tvdb_id(provider_ids: dict) -> int | None:
    tid = provider_ids.get("Tvdb") or provider_ids.get("tvdb")
    if not tid:
        return None
    tid = str(tid)
    return int(tid) if tid.isdigit() else None


def _auth_headers(token: str) -> Dict[str, str]:
    # Jellyfin 12.0 removed legacy X-Emby-Token support; Authorization: MediaBrowser
    # Token="..." is the primary form and works on all versions (Jellyfin and Emby).
    return {"Authorization": f'MediaBrowser Token="{token}"'}


async def _get(url: str, token: str, path: str, params: Optional[Dict] = None) -> Dict:
    headers = _auth_headers(token)
    full_url = f"{url.rstrip('/')}/{path.lstrip('/')}"
    for attempt in range(TIMEOUT_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
                r = await client.get(full_url, headers=headers, params=params)
            r.raise_for_status()
            return r.json()
        except httpx.TimeoutException:
            if attempt == TIMEOUT_RETRIES:
                raise
            await asyncio.sleep(2 * (attempt + 1))

async def get_item(url: str, token: str, item_id: str, user_id: Optional[str] = None) -> Optional[Dict]:
    """Fetch full metadata for a single item by ID, including MediaStreams."""
    try:
        # Use the user-scoped endpoint when a user_id is available — the admin
        # Items/{id} endpoint may omit MediaStreams for non-admin tokens.
        path = f"Users/{user_id}/Items/{item_id}" if user_id else f"Items/{item_id}"
        data = await _get(url, token, path, params={"Fields": "MediaStreams,Path"})
        return data
    except Exception:
        return None


# Items?Ids= accepts at most this many comma-separated ids per request in
# practice - stay well under any server-side query-length limit.
_ITEMS_BATCH_CHUNK = 100


async def validate_connection(url: str, token: str, user_id: Optional[str] = None) -> bool:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0), follow_redirects=False) as client:
            headers = _auth_headers(token)

            # Basic connectivity check
            r = await client.get(f"{url.rstrip('/')}/System/Info", headers=headers)
            if r.status_code != 200:
                return False

            # Optional user validation
            if user_id:
                r = await client.get(f"{url.rstrip('/')}/Users/{user_id}", headers=headers)
                return r.status_code == 200

            return True
    except Exception:
        return False

async def get_libraries(url: str, token: str, user_id: str) -> list:
    data = await _get(url, token, f"Users/{user_id}/Views")
    return data.get("Items", [])


async def get_movies(library_id: str, url: str, token: str, user_id: str) -> list:
    all_items = []
    start = 0
    page_size = PAGE_SIZE

    while True:
        data = await _get(url, token, f"Users/{user_id}/Items", params={
            "ParentId": library_id,
            "IncludeItemTypes": "Movie",
            "Recursive": True,
            "Fields": "ProviderIds,MediaStreams,Overview,Genres,CommunityRating,OfficialRating,RunTimeTicks,PremiereDate,UserData,DateCreated",
            "Limit": page_size,
            "StartIndex": start,
        })
        items = data.get("Items", [])
        all_items.extend(items)

        total = data.get("TotalRecordCount", 0)
        start += page_size
        if start >= total:
            break

    return all_items

async def get_shows(library_id: str, url: str, token: str, user_id: str) -> list:
    all_items = []
    start = 0
    page_size = PAGE_SIZE

    while True:
        data = await _get(url, token, f"Users/{user_id}/Items", params={
            "ParentId": library_id,
            "IncludeItemTypes": "Series",
            "Recursive": True,
            "Fields": "ProviderIds",
            "Limit": page_size,
            "StartIndex": start,
        })
        items = data.get("Items", [])
        all_items.extend(items)

        total = data.get("TotalRecordCount", 0)
        start += page_size
        if start >= total:
            break

    return all_items

async def get_episodes(library_id: str, url: str, token: str, user_id: str) -> list:
    all_items = []
    start = 0
    page_size = PAGE_SIZE

    while True:
        data = await _get(url, token, f"Users/{user_id}/Items", params={
            "ParentId": library_id,
            "IncludeItemTypes": "Episode",
            "Recursive": True,
            # Jellyfin returns virtual records for missing episodes unless they
            # are explicitly excluded. They have no local media file and must
            # never be imported into a user's collection.
            "ExcludeLocationTypes": "Virtual",
            "IsMissing": False,
            "Fields": "ProviderIds,MediaStreams,Overview,Genres,CommunityRating,RunTimeTicks,PremiereDate,UserData,DateCreated",
            "Limit": page_size,
            "StartIndex": start,
        })
        items = data.get("Items", [])
        all_items.extend(items)

        total = data.get("TotalRecordCount", 0)
        start += page_size
        if start >= total:
            break

    return all_items

def extract_quality(media_streams: list) -> dict:
    quality = {
        "resolution": None,
        "video_codec": None,
        "audio_codec": None,
        "audio_channels": None,
        "audio_languages": [],
        "subtitle_languages": [],
    }

    for stream in media_streams:
        stream_type = stream.get("Type", "")

        if stream_type == "Video" and not quality["video_codec"]:
            height = stream.get("Height", 0)
            width = stream.get("Width", 0)
            if width >= 3200 or height >= 2000:
                quality["resolution"] = "4K"
            elif width >= 1700 or height >= 800:
                quality["resolution"] = "1080p"
            elif width >= 1100 or height >= 540:
                quality["resolution"] = "720p"
            else:
                quality["resolution"] = f"{height}p"
            quality["video_codec"] = stream.get("Codec", "").upper()

        elif stream_type == "Audio":
            if not quality["audio_codec"]:
                quality["audio_codec"] = stream.get("Codec", "").upper()
                channels = stream.get("Channels", 0)
                if channels == 8:
                    quality["audio_channels"] = "7.1"
                elif channels == 6:
                    quality["audio_channels"] = "5.1"
                elif channels == 2:
                    quality["audio_channels"] = "2.0"
                else:
                    quality["audio_channels"] = str(channels)
            lang = stream.get("Language")
            if lang and lang not in quality["audio_languages"]:
                quality["audio_languages"].append(lang)

        elif stream_type == "Subtitle":
            lang = stream.get("Language")
            if lang and lang not in quality["subtitle_languages"]:
                quality["subtitle_languages"].append(lang)

    return quality


PUSH_TIMEOUT = httpx.Timeout(15.0)  # shorter timeout for bulk push operations

# Jellyfin takes an ISO 8601 DatePlayed; Emby 4.x answers a 500 ("String ... was
# not recognized as a valid DateTime") to that and only parses yyyyMMddHHmmss (#530).
JELLYFIN_DATE_PLAYED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
EMBY_DATE_PLAYED_FORMAT = "%Y%m%d%H%M%S"


async def mark_watched(
    url: str,
    token: str,
    user_id: str,
    item_id: str,
    client: httpx.AsyncClient | None = None,
    played_at: datetime | None = None,
    date_format: str = JELLYFIN_DATE_PLAYED_FORMAT,
) -> bool:
    """Mark a Jellyfin/Emby item as played, optionally stamped with the original watch date (naive UTC).

    If the server refuses the dated request (a version that parses DatePlayed
    differently) the item is marked played once more without a date: a watch
    with the wrong date beats a watch that never reaches the server (#530)."""
    headers = _auth_headers(token)
    endpoint = f"{url.rstrip('/')}/Users/{user_id}/PlayedItems/{item_id}"

    async def _post(c: httpx.AsyncClient) -> bool:
        if played_at:
            r = await c.post(endpoint, headers=headers, params={"DatePlayed": played_at.strftime(date_format)})
            if r.status_code < 400:
                return True
        r = await c.post(endpoint, headers=headers)
        return r.status_code < 400

    try:
        if client:
            return await _post(client)
        async with httpx.AsyncClient(timeout=PUSH_TIMEOUT, follow_redirects=False) as c:
            return await _post(c)
    except Exception:
        return False


