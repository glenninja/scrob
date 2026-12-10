"""Scrob Mobile – push notifications (N1, fork-only file, glenninja/scrob branch mobil).

When Radarr or Sonarr has imported something I requested, or put in the watchlist, a push is sent
to the iPhone. Tapping the notification opens the title page.

- GET  /mobile/push/status: public key, webhook path and number of devices.
- POST /mobile/push/subscribe, /unsubscribe: the device's subscription (from Safari).
- POST /mobile/push/test: sends a test notification to my devices.
- POST /webhooks/mobile-push/{secret}: Radarr/Sonarr call it (Settings → Connect → Webhook,
  the "On Import" event). The secret in the path is my own and replaces login. The old path
  /webhooks/mobil-push/{secret} is still accepted, since Radarr and Sonarr have it saved.

Web Push is done here with `cryptography` and `httpx`, so no new dependency is needed (RFC 8291 for
the encryption, RFC 8292 for VAPID). Everything is stored in user_settings.preferences["mobile"]["push"],
so no migrations of our own are needed. Titles I requested via the app are stored in ["mobile"]["requested"].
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

from core.mobile_i18n import language_of, pick, user_language
from core.native_watchlist import get_watchlist
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.lists import ListItem
from models.media import Media
from models.users import User, UserSettings
from routers.mobile_home import _read_mobile, _settings, _write_mobile

logger = logging.getLogger(__name__)
router = APIRouter()
hook_router = APIRouter()  # mounted under /webhooks, which is open outside the login

MAX_DEVICES = 5
MAX_REQUESTED = 500
GROUP_SECONDS = 10 * 60  # several episodes of the same series within ten minutes become one notification
SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:scrob@example.com")


# ── Pure logic (tested in tests/test_mobile_push.py) ─────────────────────────
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_vapid() -> dict:
    """A new key pair: private as 32 bytes and public as an uncompressed point, both base64url."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"private": _b64(private), "public": _b64(public)}


def vapid_header(endpoint: str, vapid: dict, now: float | None = None) -> str:
    """The Authorization header for a push service (RFC 8292): a JWT signed with ES256."""
    u = urlparse(endpoint)
    header = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps(
        {"aud": f"{u.scheme}://{u.netloc}", "exp": int(now or time.time()) + 12 * 3600, "sub": SUBJECT}, separators=(",", ":")
    ).encode())
    key = ec.derive_private_key(int.from_bytes(_unb64(vapid["private"]), "big"), ec.SECP256R1())
    r, s = decode_dss_signature(key.sign(f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={header}.{claims}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={vapid['public']}"


def encrypt(plaintext: bytes, receiver_public: str, auth: str, salt: bytes | None = None,
            ephemeral: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """Encrypts the payload for a device (RFC 8291, aes128gcm, a single record)."""
    ua_pub = _unb64(receiver_public)
    ephemeral = ephemeral or ec.generate_private_key(ec.SECP256R1())
    as_pub = ephemeral.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = ephemeral.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    key_info = b"WebPush: info\x00" + ua_pub + as_pub
    prk = HKDF(hashes.SHA256(), 32, _unb64(auth), key_info).derive(shared)
    salt = salt or os.urandom(16)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(prk)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(prk)
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)  # 0x02 = last record
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + ciphertext


def vapid_for(mobile: dict) -> tuple[dict, bool]:
    """My VAPID keys from the settings; created the first time. The second value is true if they are new."""
    push = mobile.setdefault("push", {})
    new = False
    if not push.get("vapid"):
        push["vapid"] = new_vapid()
        new = True
    if not push.get("secret"):
        push["secret"] = secrets.token_urlsafe(24)
        new = True
    return push["vapid"], new


def title_key(type_: str, tmdb_id: Any, tvdb_id: Any = None) -> dict:
    return {"type": type_, "tmdb": int(tmdb_id) if tmdb_id else None, "tvdb": int(tvdb_id) if tvdb_id else None}


def add_requested(mobile: dict, type_: str, tmdb_id: int, tvdb_id: int | None = None) -> None:
    items = [b for b in mobile.get("requested") or [] if not (b.get("type") == type_ and b.get("tmdb") == tmdb_id)]
    items.append(title_key(type_, tmdb_id, tvdb_id))
    mobile["requested"] = items[-MAX_REQUESTED:]


def find_requested(mobile: dict, type_: str, tmdb_id: int | None, tvdb_id: int | None) -> dict | None:
    for b in mobile.get("requested") or []:
        if b.get("type") != type_:
            continue
        if (tmdb_id and b.get("tmdb") == tmdb_id) or (tvdb_id and b.get("tvdb") == tvdb_id):
            return b
    return None


def parse_hook(type_: str, body: dict) -> Optional[dict]:
    """From Radarr's or Sonarr's webhook: what was imported, or None when it should not give a
    notification (test, upgrade of a file I already have, or events other than import)."""
    if body.get("eventType") != "Download" or body.get("isUpgrade"):
        return None
    if type_ == "movie":
        movie = body.get("movie") or {}
        if not movie.get("title"):
            return None
        return {"type": "movie", "title": movie["title"], "tmdb": movie.get("tmdbId"), "tvdb": None, "episodes": []}
    series = body.get("series") or {}
    if not series.get("title"):
        return None
    episodes = [
        f"S{int(e.get('seasonNumber') or 0):02d}E{int(e.get('episodeNumber') or 0):02d}"
        for e in body.get("episodes") or []
    ]
    return {"type": "series", "title": series["title"], "tmdb": series.get("tmdbId"), "tvdb": series.get("tvdbId"), "episodes": episodes}


def notification_text(h: dict, lang: str = "sv") -> dict:
    """Title, body and URL of the notification, in my language."""
    tmdb = h.get("tmdb")
    if h["type"] == "movie":
        body = pick(lang, "Filmen är nedladdad och redo att se.", "The movie has downloaded and is ready to watch.")
    elif len(h["episodes"]) == 1:
        body = pick(lang, f"{h['episodes'][0]} är nedladdat.", f"{h['episodes'][0]} has downloaded.")
    elif h["episodes"]:
        body = pick(lang, f"{len(h['episodes'])} nya avsnitt är nedladdade.", f"{len(h['episodes'])} new episodes have downloaded.")
    else:
        body = pick(lang, "Nytt är nedladdat.", "Something new has downloaded.")
    return {"title": h["title"], "body": body, "url": f"/m/title/{h['type']}/{tmdb}" if tmdb else "/m"}


# ── Sending ──────────────────────────────────────────────────────────────────
async def send_to(device: dict, vapid: dict, payload: dict, client: httpx.AsyncClient,
                  lang: str = "sv") -> tuple[bool | None, str]:
    """(True, ...) if it worked, (None, ...) if the device no longer exists (should be removed), (False, ...) on
    any other error. The second value says what happened, for example what the push service answered."""
    try:
        r = await client.post(
            device["endpoint"],
            content=encrypt(json.dumps(payload).encode(), device["keys"]["p256dh"], device["keys"]["auth"]),
            headers={
                "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                "TTL": "86400", "Urgency": "normal", "Authorization": vapid_header(device["endpoint"], vapid),
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[mobile] push: %s", e)
        return False, pick(lang, f"kom inte fram: {type(e).__name__}", f"didn't get through: {type(e).__name__}")
    host = urlparse(device["endpoint"]).netloc
    if r.status_code in (404, 410):
        return None, pick(lang, f"{host}: {r.status_code}, enheten finns inte längre",
                          f"{host}: {r.status_code}, the device no longer exists")
    if r.status_code >= 300:
        logger.warning("[mobile] push refused: %s %s %s", host, r.status_code, r.text[:200])
        return False, f"{host}: {r.status_code} {r.text[:80]}".strip()
    return True, f"{host}: {r.status_code}"


async def send_all(db: AsyncSession, row: UserSettings, payload: dict) -> tuple[int, list[str]]:
    """Sends to all my devices and removes the ones that have disappeared. Returns how many received it,
    and what each device answered (in my language)."""
    lang = language_of(_read_mobile(row))
    push = _read_mobile(row).get("push") or {}
    devices = push.get("devices") or []
    if not devices or not push.get("vapid"):
        return 0, [pick(lang, "inga enheter är registrerade", "no devices are registered")]
    ok, kept, responses = 0, [], []
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as k:
        for e in devices:
            res, detail = await send_to(e, push["vapid"], payload, k, lang)
            responses.append(detail)
            ok += res is True
            if res is not None:
                kept.append(e)
    if len(kept) != len(devices):
        # Written through _write_mobile, so that settings still under the old "mobil" key are moved at the same time.
        mobile = _write_mobile(row)
        mobile["push"] = {**(mobile.get("push") or {}), "devices": kept}
        await db.commit()
    return ok, responses


# ── Endpoints ────────────────────────────────────────────────────────────────
class SubscribeIn(BaseModel):
    endpoint: str
    keys: dict


class UnsubscribeIn(BaseModel):
    endpoint: str


async def _my_row(db: AsyncSession, user: User) -> UserSettings:
    row = await _settings(db, user.id)
    if row is None:
        # Without a settings row there is no chosen language, so this is Swedish (the default).
        raise HTTPException(status_code=409, detail="Inställningar saknas")
    return row


@router.get("/push/status")
async def status(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    row = await _my_row(db, user)
    moved = "mobil" in (row.preferences or {})
    mobile = _write_mobile(row)
    vapid, new = vapid_for(mobile)
    # Also saved when the keys were only moved from the old "mobil" key.
    if new or moved:
        await db.commit()
    push = mobile["push"]
    return {
        "public_key": vapid["public"],
        "devices": len(push.get("devices") or []),
        "hook_path": f"/api/proxy/webhooks/mobile-push/{push['secret']}",
    }


@router.post("/push/subscribe")
async def subscribe(body: SubscribeIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    if urlparse(body.endpoint).scheme != "https" or not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(status_code=400, detail=pick(await user_language(db, user.id), "Ogiltig prenumeration", "Invalid subscription"))
    mobile = _write_mobile(await _my_row(db, user))
    vapid_for(mobile)
    push = mobile["push"]
    devices = [e for e in push.get("devices") or [] if e["endpoint"] != body.endpoint]
    devices.append({"endpoint": body.endpoint, "keys": {"p256dh": body.keys["p256dh"], "auth": body.keys["auth"]}})
    push["devices"] = devices[-MAX_DEVICES:]
    await db.commit()
    return {"devices": len(push["devices"])}


@router.post("/push/unsubscribe")
async def unsubscribe(body: UnsubscribeIn, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    mobile = _write_mobile(await _my_row(db, user))
    push = mobile.setdefault("push", {})
    push["devices"] = [e for e in push.get("devices") or [] if e["endpoint"] != body.endpoint]
    await db.commit()
    return {"devices": len(push["devices"])}


@router.post("/push/test")
async def test(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user_or_api_key)):
    row = await _my_row(db, user)
    body = pick(language_of(_read_mobile(row)), "Notiser fungerar.", "Notifications work.")
    ok, responses = await send_all(db, row, {"title": "Scrob", "body": body, "url": "/m/settings"})
    return {"sent": ok, "responses": responses}


# ── Webhook from Radarr and Sonarr ───────────────────────────────────────────
_last_notification: dict[tuple[int, str, int], float] = {}


async def _in_watchlist(db: AsyncSession, uid: int, type_: str, tmdb_id: int | None) -> bool:
    if not tmdb_id:
        return False
    wl = await get_watchlist(db, uid)
    if wl is None:
        return False
    row = (await db.execute(
        select(ListItem.id)
        .join(Media, Media.id == ListItem.media_id)
        .where(
            ListItem.list_id == wl.id, ListItem.season_number.is_(None), Media.tmdb_id == tmdb_id,
            Media.media_type == (MediaType.movie if type_ == "movie" else MediaType.series),
        ).limit(1)
    )).first()
    return row is not None


async def _row_for_secret(db: AsyncSession, secret: str) -> UserSettings | None:
    """The settings row whose push secret this is: first under the new key, then under the old
    preferences["mobil"]["push"]["hemlig"] for settings that have not been moved yet."""
    row = (await db.execute(
        select(UserSettings).where(UserSettings.preferences["mobile"]["push"]["secret"].astext == secret)
    )).scalar_one_or_none()
    if row is None:
        row = (await db.execute(
            select(UserSettings).where(UserSettings.preferences["mobil"]["push"]["hemlig"].astext == secret)
        )).scalar_one_or_none()
    return row


@hook_router.post("/mobile-push/{secret}")
@hook_router.post("/mobil-push/{secret}")  # old path, saved in Radarr and Sonarr
async def hook(secret: str, body: dict, db: AsyncSession = Depends(get_db)):
    if len(secret) < 16:
        raise HTTPException(status_code=404)
    row = await _row_for_secret(db, secret)
    if row is None:
        raise HTTPException(status_code=404)
    # Sonarr sends "series", Radarr "movie".
    h = parse_hook("series" if "series" in body else "movie", body)
    if h is None:
        return {"notified": False}
    hit = find_requested(_read_mobile(row), h["type"], h["tmdb"], h["tvdb"])
    if hit and not h["tmdb"]:
        h["tmdb"] = hit.get("tmdb")
    if not hit and not await _in_watchlist(db, row.user_id, h["type"], h["tmdb"]):
        return {"notified": False}
    now = time.time()
    key = (row.user_id, h["type"], h["tmdb"] or hash(h["title"]))
    if now - _last_notification.get(key, 0) < GROUP_SECONDS:
        return {"notified": False}
    _last_notification[key] = now
    # The language is read when the notification is sent (there is no request from the app).
    sent, responses = await send_all(db, row, notification_text(h, language_of(_read_mobile(row))))
    logger.info("[mobile] push for %s: %s", h["title"], responses)
    return {"notified": True, "sent": sent, "responses": responses}
