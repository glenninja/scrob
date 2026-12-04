"""Scrob Mobil – läser Sonarr, Radarr och Jellyfin direkt åt Hem. Fork-egen fil.

Bara läsning. Varje anrop har kort tidsgräns och svaren sparas en minut per
server, så att Hem inte blir långsam när en tjänst är seg eller nere. Vid fel
returneras None, och Hem visar då det Scrob själv vet.
"""

import hashlib
import logging
import time
from datetime import datetime
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

TIDSGRANS = httpx.Timeout(4.0, connect=2.0)
LIVSLANGD = 60.0
_CACHE: dict[str, tuple[float, Any]] = {}


async def _hamta(nyckel: str, url: str, headers: dict, params: dict | None = None) -> Optional[Any]:
    # Nyckeln innehåller en hash av token och url, så att olika användare
    # (med egna Sonarr/Radarr/Jellyfin-nycklar) aldrig delar svar.
    nyckel = f"{nyckel}|{hashlib.sha256(repr(sorted(headers.items())).encode()).hexdigest()[:16]}"
    traff = _CACHE.get(nyckel)
    if traff and time.monotonic() - traff[0] < LIVSLANGD:
        return traff[1]
    try:
        async with httpx.AsyncClient(timeout=TIDSGRANS, follow_redirects=False) as klient:
            svar = await klient.get(url, headers=headers, params=params)
        svar.raise_for_status()
        data = svar.json()
    except Exception as e:  # nätverk, 401, trasig JSON …
        logger.warning("[mobil] %s kunde inte hämtas: %s", url.split("?")[0], e)
        data = None
    _CACHE[nyckel] = (time.monotonic(), data)
    return data


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


async def sonarr_slappt(url: str, token: str, start: datetime, slut: datetime) -> Optional[list[dict]]:
    """Avsnitt av bevakade serier som sänts mellan start och slut."""
    bas = url.rstrip("/")
    params = {"start": _iso(start), "end": _iso(slut), "unmonitored": "false", "includeSeries": "true"}
    return await _hamta(f"sonarr-kal|{bas}|{start:%Y%m%d%H}", f"{bas}/api/v3/calendar", {"X-Api-Key": token}, params)


async def radarr_slappt(url: str, token: str, start: datetime, slut: datetime) -> Optional[list[dict]]:
    """Bevakade filmer med något releasedatum mellan start och slut."""
    bas = url.rstrip("/")
    params = {"start": _iso(start), "end": _iso(slut), "unmonitored": "false"}
    return await _hamta(f"radarr-kal|{bas}|{start:%Y%m%d%H}", f"{bas}/api/v3/calendar", {"X-Api-Key": token}, params)


async def ko(url: str, token: str, falt: str) -> set[int]:
    """Id:n (episodeId eller movieId) som laddas ner just nu."""
    bas = url.rstrip("/")
    data = await _hamta(f"ko|{bas}", f"{bas}/api/v3/queue", {"X-Api-Key": token}, {"pageSize": 500})
    poster = (data or {}).get("records", []) if isinstance(data, dict) else []
    return {p[falt] for p in poster if isinstance(p.get(falt), int)}


async def jellyfin_paborjade(url: str, token: str, anvandare: str) -> Optional[list[dict]]:
    """Filmer som är påbörjade men inte färdigsedda (Jellyfins Fortsätt titta)."""
    bas = url.rstrip("/")
    params = {
        "IncludeItemTypes": "Movie", "MediaTypes": "Video", "Limit": 20,
        "Fields": "ProviderIds", "EnableImages": "false",
    }
    data = await _hamta(
        f"jf-resume|{bas}|{anvandare}", f"{bas}/Users/{anvandare}/Items/Resume",
        {"Authorization": f'MediaBrowser Token="{token}"'}, params,
    )
    return (data or {}).get("Items") if isinstance(data, dict) else None
