import httpx
import logging
import time
from typing import Optional, List, Dict, Any, Set, Tuple

logger = logging.getLogger(__name__)

# Same brief library cache as core/radarr.py.
_LIBRARY_CACHE: Dict[str, tuple] = {}
_LIBRARY_TTL = 300.0
_LIBRARY_FAILURE_TTL = 60.0


async def _get_library(url: str, token: str) -> Optional[Tuple[Set[int], Set[int], Set[int], Set[int]]]:
    """(tmdb ids, tvdb ids, monitored tmdb ids, monitored tvdb ids) of every
    series in Sonarr, cached per server; None on failure. tmdbId only exists
    on Sonarr v4+."""
    key = f"{url.rstrip('/')}|{token}"
    cached = _LIBRARY_CACHE.get(key)
    if cached:
        ts, ids = cached
        ttl = _LIBRARY_TTL if ids is not None else _LIBRARY_FAILURE_TTL
        if time.monotonic() - ts < ttl:
            return ids
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                f"{url.rstrip('/')}/api/v3/series",
                headers={"X-Api-Key": token}
            )
            response.raise_for_status()
            series = response.json()
            monitored = [s for s in series if s.get("monitored")]
            ids = (
                {s["tmdbId"] for s in series if s.get("tmdbId")},
                {s["tvdbId"] for s in series if s.get("tvdbId")},
                {s["tmdbId"] for s in monitored if s.get("tmdbId")},
                {s["tvdbId"] for s in monitored if s.get("tvdbId")},
            )
        _LIBRARY_CACHE[key] = (time.monotonic(), ids)
        return ids
    except Exception as e:
        logger.error(f"Failed to fetch Sonarr series list: {e}")
        _LIBRARY_CACHE[key] = (time.monotonic(), None)
        return None


async def get_all_series_ids(url: str, token: str) -> Optional[Tuple[Set[int], Set[int]]]:
    """(tmdb ids, tvdb ids) of every series in Sonarr; None on failure."""
    lib = await _get_library(url, token)
    return lib[:2] if lib else None


async def get_monitored_series_ids(url: str, token: str) -> Optional[Tuple[Set[int], Set[int]]]:
    """(tmdb ids, tvdb ids) of series Sonarr has flagged monitored; None on failure."""
    lib = await _get_library(url, token)
    return lib[2:] if lib else None


async def validate_connection(url: str, token: str) -> bool:
    """Check if we can connect to Sonarr and if the API key is valid."""
    try:
        url = url.rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                f"{url}/api/v3/system/status",
                headers={"X-Api-Key": token}
            )
            return response.status_code == 200
    except Exception as e:
        logger.error(f"Sonarr connection validation failed: {e}")
        return False

async def get_root_folders(url: str, token: str) -> List[Dict[str, Any]]:
    """Fetch root folders from Sonarr."""
    try:
        url = url.rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                f"{url}/api/v3/rootfolder",
                headers={"X-Api-Key": token}
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to fetch Sonarr root folders: {e}")
        return []

async def get_quality_profiles(url: str, token: str) -> List[Dict[str, Any]]:
    """Fetch quality profiles from Sonarr."""
    try:
        url = url.rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                f"{url}/api/v3/qualityprofile",
                headers={"X-Api-Key": token}
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to fetch Sonarr quality profiles: {e}")
        return []

async def get_tags(url: str, token: str) -> List[Dict[str, Any]]:
    """Fetch tags from Sonarr."""
    try:
        url = url.rstrip("/")
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                f"{url}/api/v3/tag",
                headers={"X-Api-Key": token}
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to fetch Sonarr tags: {e}")
        return []


