"""Scrob Mobil – städar Att se. Fork-egen fil (grenen mobil).

Det jag faktiskt sett tas bort ur Att se (den egna bevakningslistan):
- en film när jag sett den efter att den lades i listan,
- en serie när den är avslutad (Ended eller Canceled hos TMDB), alla avsnitt
  är sedda (specialavsnitt räknas inte) och något av dem setts efter att
  serien lades i listan. En serie som fortsätter ligger kvar, så att nästa
  säsong syns på Hem.

En titel jag lägger tillbaka efter att ha sett den (för att se om) ligger
kvar tills jag ser den igen. Borttagningen går via listans vanliga väg
(remove_list_item), så att den följer med till Trakt, Plex och de andra.
Städningen körs i bakgrunden när Hem eller Hyllan hämtas, högst var tionde
minut per användare.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.native_watchlist import get_watchlist
from core.rewatch import capped_season_episode_counts
from db import AsyncSessionLocal
from models.base import MediaType
from models.events import WatchEvent
from models.lists import ListItem
from models.media import Media
from models.show import Show
from models.users import User

logger = logging.getLogger(__name__)

INTERVALL_SEK = 10 * 60
AVSLUTAD = {"ended", "canceled", "cancelled"}
_senast: dict[int, float] = {}


def serie_klar(per_sasong_antal: dict[int, int], sedda_per_sasong: dict[int, int]) -> bool:
    """Alla sända avsnitt sedda. Specialavsnitt (säsong 0) räknas inte, och en
    serie utan avsnittsdata räknas aldrig som klar."""
    vanliga = {s: n for s, n in per_sasong_antal.items() if s != 0}
    total = sum(vanliga.values())
    if total <= 0:
        return False
    sedda = sum(min(sedda_per_sasong.get(s, 0), n) for s, n in vanliga.items())
    return sedda >= total


def serie_avslutad(status: str | None) -> bool:
    """TMDB:s status säger att inga fler avsnitt kommer. Okänd status räknas som pågående."""
    return (status or "").strip().lower() in AVSLUTAD


def sedd_efter(senast_sedd: datetime | None, tillagd: datetime | None) -> bool:
    """Sedd efter att den lades i Att se (eller när det inte går att veta när den lades till)."""
    if senast_sedd is None:
        return False
    return tillagd is None or senast_sedd >= tillagd


async def att_ta_bort(db: AsyncSession, uid: int) -> list[int]:
    """ListItem-id i Att se som är sedda och ska bort."""
    lista = await get_watchlist(db, uid)
    if lista is None:
        return []
    rader = (await db.execute(
        select(ListItem.id, ListItem.added_at, Media.id, Media.media_type, Media.tmdb_id)
        .join(Media, Media.id == ListItem.media_id)
        .where(ListItem.list_id == lista.id, ListItem.season_number.is_(None))
    )).all()
    bort: list[int] = []

    filmer = {mid: (iid, tillagd) for iid, tillagd, mid, mt, _ in rader if mt == MediaType.movie}
    if filmer:
        for mid, senast in (await db.execute(
            select(WatchEvent.media_id, func.max(WatchEvent.watched_at))
            .where(WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
                   WatchEvent.media_id.in_(list(filmer)))
            .group_by(WatchEvent.media_id)
        )).all():
            iid, tillagd = filmer[mid]
            if sedd_efter(senast, tillagd):
                bort.append(iid)

    serier = {tmdb: (iid, tillagd) for iid, tillagd, _, mt, tmdb in rader if mt == MediaType.series and tmdb}
    if serier:
        shower = (await db.execute(select(Show).where(Show.tmdb_id.in_(list(serier))))).scalars().all()
        for show in shower:
            if not serie_avslutad(show.status):
                continue
            iid, tillagd = serier[show.tmdb_id]
            sedda = (await db.execute(
                select(Media.season_number, func.count(func.distinct(Media.episode_number)), func.max(WatchEvent.watched_at))
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .where(Media.show_id == show.id, WatchEvent.user_id == uid, WatchEvent.completed == True)  # noqa: E712
                .group_by(Media.season_number)
            )).all()
            if not sedda:
                continue
            per_sasong = {s: n for s, n, _ in sedda if s is not None}
            senast = max((t for _, _, t in sedda if t is not None), default=None)
            if sedd_efter(senast, tillagd) and serie_klar(capped_season_episode_counts(show), per_sasong):
                bort.append(iid)
    return bort


async def _stada(uid: int) -> None:
    from routers.lists import remove_list_item
    try:
        async with AsyncSessionLocal() as db:
            ids = await att_ta_bort(db, uid)
            if not ids:
                return
            user = await db.get(User, uid)
            lista = await get_watchlist(db, uid)
            if user is None or lista is None:
                return
            for iid in ids:
                try:
                    await remove_list_item(lista.id, iid, db=db, current_user=user)
                except Exception:
                    logger.warning("Att se: kunde inte ta bort list item %s", iid, exc_info=True)
            logger.info("Att se: tog bort %d sedda titlar för användare %s", len(ids), uid)
    except Exception:
        logger.warning("Att se: städningen misslyckades för användare %s", uid, exc_info=True)


def schemalagg(bakgrund, uid: int) -> None:
    """Lägg städningen i FastAPIs BackgroundTasks, högst var tionde minut."""
    nu = time.monotonic()
    if nu - _senast.get(uid, -INTERVALL_SEK) < INTERVALL_SEK:
        return
    _senast[uid] = nu
    bakgrund.add_task(_stada, uid)
