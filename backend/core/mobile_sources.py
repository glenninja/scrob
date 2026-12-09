"""Scrob Mobile – reads Sonarr, Radarr and Jellyfin directly for Home. Fork-only file.

Read-only. Every call has a short timeout and the responses are cached for one
minute per server, so that Home does not get slow when a service is sluggish or
down. On error None is returned, and Home then shows what Scrob itself knows.
"""

import hashlib
import logging
import time
from datetime import datetime
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(4.0, connect=2.0)
LIFETIME = 60.0
_CACHE: dict[str, tuple[float, Any]] = {}


async def _fetch(key: str, url: str, headers: dict, params: dict | None = None) -> Optional[Any]:
    # The key contains a hash of the token and url, so that different users
    # (with their own Sonarr/Radarr/Jellyfin keys) never share responses.
    key = f"{key}|{hashlib.sha256(repr(sorted(headers.items())).encode()).hexdigest()[:16]}"
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < LIFETIME:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            resp = await client.get(url, headers=headers, params=params)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:  # network, 401, broken JSON …
        logger.warning("[mobile] %s could not be fetched: %s", url.split("?")[0], e)
        data = None
    _CACHE[key] = (time.monotonic(), data)
    return data


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


async def sonarr_released(url: str, token: str, start: datetime, end: datetime) -> Optional[list[dict]]:
    """Episodes of monitored series that aired between start and end."""
    base = url.rstrip("/")
    params = {"start": _iso(start), "end": _iso(end), "unmonitored": "false", "includeSeries": "true"}
    return await _fetch(f"sonarr-cal|{base}|{start:%Y%m%d%H}", f"{base}/api/v3/calendar", {"X-Api-Key": token}, params)


async def radarr_released(url: str, token: str, start: datetime, end: datetime) -> Optional[list[dict]]:
    """Monitored movies with any release date between start and end."""
    base = url.rstrip("/")
    params = {"start": _iso(start), "end": _iso(end), "unmonitored": "false"}
    return await _fetch(f"radarr-cal|{base}|{start:%Y%m%d%H}", f"{base}/api/v3/calendar", {"X-Api-Key": token}, params)


async def queue_records(url: str, token: str) -> list[dict]:
    """The download queue in Sonarr or Radarr, with series or movie respectively (for the TMDB id)."""
    base = url.rstrip("/")
    params = {"pageSize": 500, "includeSeries": "true", "includeMovie": "true"}
    data = await _fetch(f"queue|{base}", f"{base}/api/v3/queue", {"X-Api-Key": token}, params)
    return [r for r in ((data or {}).get("records") or [])] if isinstance(data, dict) else []


def _size(r: dict) -> tuple[float, float]:
    return float(r.get("size") or 0), float(r.get("sizeleft") or 0)


async def queue(url: str, token: str, field: str) -> dict[int, tuple[float, float]]:
    """What is downloading right now: id (episodeId or movieId) -> (size, left)."""
    out: dict[int, tuple[float, float]] = {}
    for r in await queue_records(url, token):
        if isinstance(r.get(field), int):
            s, left = out.get(r[field], (0.0, 0.0))
            rs, rl = _size(r)
            out[r[field]] = (s + rs, left + rl)
    return out


def queue_by_tmdb(records: list[dict], key: str) -> dict[int, tuple[float, float]]:
    """The queue summed per TMDB id; key is "series" (Sonarr) or "movie" (Radarr)."""
    out: dict[int, tuple[float, float]] = {}
    for r in records:
        tmdb = (r.get(key) or {}).get("tmdbId")
        if isinstance(tmdb, int) and tmdb:
            s, left = out.get(tmdb, (0.0, 0.0))
            rs, rl = _size(r)
            out[tmdb] = (s + rs, left + rl)
    return out


def percent(size: float, left: float) -> int | None:
    """How much has been downloaded, 0–100, or None when the size is unknown."""
    if size <= 0:
        return None
    return max(0, min(100, int((size - left) * 100 / size)))


async def jellyfin_in_progress(url: str, token: str, user: str) -> Optional[list[dict]]:
    """Movies that are started but not finished (Jellyfin's Continue Watching)."""
    base = url.rstrip("/")
    params = {
        "IncludeItemTypes": "Movie", "MediaTypes": "Video", "Limit": 20,
        "Fields": "ProviderIds", "EnableImages": "false",
    }
    data = await _fetch(
        f"jf-resume|{base}|{user}", f"{base}/Users/{user}/Items/Resume",
        {"Authorization": f'MediaBrowser Token="{token}"'}, params,
    )
    return (data or {}).get("Items") if isinstance(data, dict) else None
