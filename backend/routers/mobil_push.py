"""Scrob Mobil – pushnotiser (N1, fork-egen fil, glenninja/scrob grenen mobil).

När Radarr eller Sonarr har importerat något jag begärt, eller lagt i Att se, skickas en push till
iPhonen. Ett tryck på notisen öppnar titelsidan.

- GET  /mobil/push/status: publik nyckel, webhook-adress och antal enheter.
- POST /mobil/push/prenumerera, /avprenumerera: enhetens prenumeration (från Safari).
- POST /mobil/push/test: skickar en testnotis till mina enheter.
- POST /webhooks/mobil-push/{hemlig}: Radarr/Sonarr anropar den (Settings → Connect → Webhook,
  händelsen "On Import"). Hemligheten i adressen är min egen och ersätter inloggning.

Web Push görs här med `cryptography` och `httpx`, så inget nytt beroende behövs (RFC 8291 för
krypteringen, RFC 8292 för VAPID). Allt sparas i user_settings.preferences["mobil"]["push"],
så inga egna migrationer behövs. Titlar jag begärt via appen sparas i ["mobil"]["begart"].
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from db import get_db
from dependencies import get_current_user_or_api_key
from models.users import User, UserSettings

logger = logging.getLogger(__name__)
router = APIRouter()
hook_router = APIRouter()  # monteras under /webhooks, som är öppet utanför inloggningen

MAX_ENHETER = 5
MAX_BEGART = 500
SAMLA_SEK = 10 * 60  # flera avsnitt av samma serie inom tio minuter blir en notis
AMNE = os.environ.get("VAPID_SUBJECT", "mailto:scrob@example.com")


# ── Ren logik (testas i tests/test_mobil_push.py) ────────────────────────────
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ny_vapid() -> dict:
    """Ett nytt nyckelpar: privat som 32 byte och publik som okomprimerad punkt, båda base64url."""
    nyckel = ec.generate_private_key(ec.SECP256R1())
    privat = nyckel.private_numbers().private_value.to_bytes(32, "big")
    publik = nyckel.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"privat": _b64(privat), "publik": _b64(publik)}


def vapid_rubrik(endpoint: str, vapid: dict, nu: float | None = None) -> str:
    """Authorization-rubriken för en push-tjänst (RFC 8292): en JWT signerad med ES256."""
    u = urlparse(endpoint)
    rubrik = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    krav = _b64(json.dumps(
        {"aud": f"{u.scheme}://{u.netloc}", "exp": int(nu or time.time()) + 12 * 3600, "sub": AMNE}, separators=(",", ":")
    ).encode())
    nyckel = ec.derive_private_key(int.from_bytes(_unb64(vapid["privat"]), "big"), ec.SECP256R1())
    r, s = decode_dss_signature(nyckel.sign(f"{rubrik}.{krav}".encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={rubrik}.{krav}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={vapid['publik']}"


def kryptera(klartext: bytes, mottagare_publik: str, auth: str, salt: bytes | None = None,
             tillfallig: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """Krypterar nyttolasten för en enhet (RFC 8291, aes128gcm, en enda post)."""
    ua_pub = _unb64(mottagare_publik)
    tillfallig = tillfallig or ec.generate_private_key(ec.SECP256R1())
    as_pub = tillfallig.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    delad = tillfallig.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    nyckel_info = b"WebPush: info\x00" + ua_pub + as_pub
    prk = HKDF(hashes.SHA256(), 32, _unb64(auth), nyckel_info).derive(delad)
    salt = salt or os.urandom(16)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(prk)
    chiffer = AESGCM(cek).encrypt(nonce, klartext + b"\x02", None)  # 0x02 = sista posten
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + chiffer


def vapid_for(mobil: dict) -> tuple[dict, bool]:
    """Mina VAPID-nycklar ur inställningarna; skapas första gången. Andra värdet är sant om de är nya."""
    push = mobil.setdefault("push", {})
    ny = False
    if not push.get("vapid"):
        push["vapid"] = ny_vapid()
        ny = True
    if not push.get("hemlig"):
        push["hemlig"] = secrets.token_urlsafe(24)
        ny = True
    return push["vapid"], ny


def titelnyckel(typ: str, tmdb_id: Any, tvdb_id: Any = None) -> dict:
    return {"typ": typ, "tmdb": int(tmdb_id) if tmdb_id else None, "tvdb": int(tvdb_id) if tvdb_id else None}


def lagg_till_begart(mobil: dict, typ: str, tmdb_id: int, tvdb_id: int | None = None) -> None:
    lista = [b for b in mobil.get("begart") or [] if not (b.get("typ") == typ and b.get("tmdb") == tmdb_id)]
    lista.append(titelnyckel(typ, tmdb_id, tvdb_id))
    mobil["begart"] = lista[-MAX_BEGART:]


def hittad_i_begart(mobil: dict, typ: str, tmdb_id: int | None, tvdb_id: int | None) -> dict | None:
    for b in mobil.get("begart") or []:
        if b.get("typ") != typ:
            continue
        if (tmdb_id and b.get("tmdb") == tmdb_id) or (tvdb_id and b.get("tvdb") == tvdb_id):
            return b
    return None


def tolka_hook(typ: str, kropp: dict) -> Optional[dict]:
    """Ur Radarrs eller Sonarrs webhook: vad som importerats, eller None när det inte ska ge en notis
    (test, uppgradering av en fil jag redan har, eller andra händelser än import)."""
    if kropp.get("eventType") != "Download" or kropp.get("isUpgrade"):
        return None
    if typ == "film":
        film = kropp.get("movie") or {}
        if not film.get("title"):
            return None
        return {"typ": "film", "titel": film["title"], "tmdb": film.get("tmdbId"), "tvdb": None, "avsnitt": []}
    serie = kropp.get("series") or {}
    if not serie.get("title"):
        return None
    avsnitt = [
        f"S{int(e.get('seasonNumber') or 0):02d}E{int(e.get('episodeNumber') or 0):02d}"
        for e in kropp.get("episodes") or []
    ]
    return {"typ": "serie", "titel": serie["title"], "tmdb": serie.get("tmdbId"), "tvdb": serie.get("tvdbId"), "avsnitt": avsnitt}


def notistext(h: dict) -> dict:
    """Rubrik, text och adress för notisen."""
    tmdb = h.get("tmdb")
    if h["typ"] == "film":
        text = "Filmen är nedladdad och redo att se."
    elif len(h["avsnitt"]) == 1:
        text = f"{h['avsnitt'][0]} är nedladdat."
    elif h["avsnitt"]:
        text = f"{len(h['avsnitt'])} nya avsnitt är nedladdade."
    else:
        text = "Nytt är nedladdat."
    return {"titel": h["titel"], "text": text, "url": f"/m/titel/{h['typ']}/{tmdb}" if tmdb else "/m"}


# ── Skicka ───────────────────────────────────────────────────────────────────
async def skicka_till(enhet: dict, vapid: dict, nyttolast: dict, klient: httpx.AsyncClient) -> tuple[bool | None, str]:
    """(True, ...) om det gick, (None, ...) om enheten inte finns längre (ska tas bort), (False, ...) vid annat fel.
    Andra värdet säger vad som hände, till exempel vad push-tjänsten svarade."""
    try:
        r = await klient.post(
            enhet["endpoint"],
            content=kryptera(json.dumps(nyttolast).encode(), enhet["keys"]["p256dh"], enhet["keys"]["auth"]),
            headers={
                "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                "TTL": "86400", "Urgency": "normal", "Authorization": vapid_rubrik(enhet["endpoint"], vapid),
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[mobil] push: %s", e)
        return False, f"kom inte fram: {type(e).__name__}"
    host = urlparse(enhet["endpoint"]).netloc
    if r.status_code in (404, 410):
        return None, f"{host}: {r.status_code}, enheten finns inte längre"
    if r.status_code >= 300:
        logger.warning("[mobil] push nekades: %s %s %s", host, r.status_code, r.text[:200])
        return False, f"{host}: {r.status_code} {r.text[:80]}".strip()
    return True, f"{host}: {r.status_code}"


async def skicka_alla(db: AsyncSession, rad: UserSettings, nyttolast: dict) -> tuple[int, list[str]]:
    """Skickar till alla mina enheter och tar bort de som försvunnit. Returnerar hur många som tog emot,
    och vad varje enhet svarade."""
    mobil = (rad.preferences or {}).get("mobil") or {}
    push = mobil.get("push") or {}
    enheter = push.get("enheter") or []
    if not enheter or not push.get("vapid"):
        return 0, ["inga enheter är registrerade"]
    ok, kvar, svar = 0, [], []
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as k:
        for e in enheter:
            res, detalj = await skicka_till(e, push["vapid"], nyttolast, k)
            svar.append(detalj)
            ok += res is True
            if res is not None:
                kvar.append(e)
    if len(kvar) != len(enheter):
        push["enheter"] = kvar
        flag_modified(rad, "preferences")
        await db.commit()
    return ok, svar


# ── Endpoints ────────────────────────────────────────────────────────────────
class PrenIn(BaseModel):
    endpoint: str
    keys: dict


class AvIn(BaseModel):
    endpoint: str


async def _min_rad(db: AsyncSession, user: User) -> UserSettings:
    rad = (await db.execute(select(UserSettings).where(UserSettings.user_id == user.id))).scalar_one_or_none()
    if rad is None:
        raise HTTPException(status_code=409, detail="Inställningar saknas")
    return rad


def _mobil(rad: UserSettings) -> dict:
    prefs = dict(rad.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    prefs["mobil"] = mobil
    rad.preferences = prefs
    flag_modified(rad, "preferences")
    return mobil


@router.get("/push/status")
async def status(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    rad = await _min_rad(db, user)
    mobil = _mobil(rad)
    vapid, ny = vapid_for(mobil)
    if ny:
        await db.commit()
    push = mobil["push"]
    return {
        "publik_nyckel": vapid["publik"],
        "enheter": len(push.get("enheter") or []),
        "hook_vag": f"/api/proxy/webhooks/mobil-push/{push['hemlig']}",
    }


@router.post("/push/prenumerera")
async def prenumerera(body: PrenIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    if not urlparse(body.endpoint).scheme == "https" or not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(status_code=400, detail="Ogiltig prenumeration")
    rad = await _min_rad(db, user)
    mobil = _mobil(rad)
    vapid_for(mobil)
    push = mobil["push"]
    enheter = [e for e in push.get("enheter") or [] if e["endpoint"] != body.endpoint]
    enheter.append({"endpoint": body.endpoint, "keys": {"p256dh": body.keys["p256dh"], "auth": body.keys["auth"]}})
    push["enheter"] = enheter[-MAX_ENHETER:]
    await db.commit()
    return {"enheter": len(push["enheter"])}


@router.post("/push/avprenumerera")
async def avprenumerera(body: AvIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    rad = await _min_rad(db, user)
    mobil = _mobil(rad)
    push = mobil.setdefault("push", {})
    push["enheter"] = [e for e in push.get("enheter") or [] if e["endpoint"] != body.endpoint]
    await db.commit()
    return {"enheter": len(push["enheter"])}


@router.post("/push/test")
async def test(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    rad = await _min_rad(db, user)
    ok, svar = await skicka_alla(db, rad, {"titel": "Scrob", "text": "Notiser fungerar.", "url": "/m/installningar"})
    return {"skickade": ok, "svar": svar}


# ── Webhook från Radarr och Sonarr ───────────────────────────────────────────
_senast_notis: dict[tuple[int, str, int], float] = {}


async def _i_att_se(db: AsyncSession, uid: int, typ: str, tmdb_id: int | None) -> bool:
    if not tmdb_id:
        return False
    from core.native_watchlist import get_watchlist
    from models.base import MediaType
    from models.lists import ListItem
    from models.media import Media
    lista = await get_watchlist(db, uid)
    if lista is None:
        return False
    rad = (await db.execute(
        select(ListItem.id)
        .join(Media, Media.id == ListItem.media_id)
        .where(
            ListItem.list_id == lista.id, ListItem.season_number.is_(None), Media.tmdb_id == tmdb_id,
            Media.media_type == (MediaType.movie if typ == "film" else MediaType.series),
        ).limit(1)
    )).first()
    return rad is not None


@hook_router.post("/mobil-push/{hemlig}")
async def hook(hemlig: str, kropp: dict, db: AsyncSession = Depends(get_db)):
    if len(hemlig) < 16:
        raise HTTPException(status_code=404)
    rad = (await db.execute(
        select(UserSettings).where(UserSettings.preferences["mobil"]["push"]["hemlig"].astext == hemlig)
    )).scalar_one_or_none()
    if rad is None:
        raise HTTPException(status_code=404)
    # Sonarr skickar "series", Radarr "movie".
    h = tolka_hook("serie" if "series" in kropp else "film", kropp)
    if h is None:
        return {"notis": False}
    mobil = (rad.preferences or {}).get("mobil") or {}
    traff = hittad_i_begart(mobil, h["typ"], h["tmdb"], h["tvdb"])
    if traff and not h["tmdb"]:
        h["tmdb"] = traff.get("tmdb")
    if not traff and not await _i_att_se(db, rad.user_id, h["typ"], h["tmdb"]):
        return {"notis": False}
    nu = time.time()
    nyckel = (rad.user_id, h["typ"], h["tmdb"] or hash(h["titel"]))
    if nu - _senast_notis.get(nyckel, 0) < SAMLA_SEK:
        return {"notis": False}
    _senast_notis[nyckel] = nu
    skickade, svar = await skicka_alla(db, rad, notistext(h))
    logger.info("[mobil] push för %s: %s", h["titel"], svar)
    return {"notis": True, "skickade": skickade, "svar": svar}
