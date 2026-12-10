"""Scrob Mobile – trailers as standalone video files (fork-owned file, glenninja/scrob branch mobil).

YouTube's embedded player always shows the title, logo and buttons. Here the server instead
fetches the trailer as an mp4 with yt-dlp, so that the app can play it in Safari's own <video>
without YouTube's UI.

- prepare(keys): fetches the trailers shown in Featured and For You in the background (two at a time).
- GET /mobile/trailer-files/{key}.mp4: the file (with Range), or 404 if it has not been fetched yet.
- Cleanup after every round: files that are no longer shown are removed after MAX_AGE, and
  the folder is kept below MAX_BYTES (oldest first). Partial files are removed after an hour.

The app only uses the file when the card says it exists (file_ready), otherwise YouTube as before.

After the download ffmpeg measures each file (analyze): where the picture ends against the black
borders (the cinema format's bars), and where the trailer starts after the studio logos (black
transitions at the beginning). The result is saved next to the file as {key}.json and goes along
with the cards (trailer_start, trailer_crop).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from core.mobile_i18n import resolve, user_language

from core.config import settings
from db import get_db
from dependencies import get_current_user_or_api_key
from models.users import User

log = logging.getLogger(__name__)
router = APIRouter()

FOLDER: Path = Path(os.environ.get("MOBILE_TRAILER_DIR") or settings.data_dir / "trailers")
YTDLP = os.environ.get("MOBILE_YTDLP", "/opt/ytdlp/bin/yt-dlp")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_BYTES = int(float(os.environ.get("MOBILE_TRAILER_MAX_GB", "1.5")) * 1024**3)
MAX_AGE = 24 * 3600        # a file that is no longer shown may stay this long
PARTIAL_AGE = 3600         # partial downloads
RETRY_AFTER = 30 * 60      # a trailer that could not be fetched is retried after this long
TIMEOUT = 240              # seconds per download
CONCURRENCY = 2
FFMPEG = os.environ.get("MOBILE_FFMPEG", "ffmpeg")
DEFAULT_START = 2.0        # without black transitions at the start (skips most studio logos)
MAX_START = 10.0           # never starts later than this
FORMAT = (
    # H.264 and AAC in mp4 play in Safari; at most 720p is enough for the card size.
    "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]"
    "/b[height<=720][vcodec^=avc1][ext=mp4]"
)

_current: set[str] = set()        # what is shown right now (always kept during cleanup)
_in_progress: set[str] = set()
_failed: dict[str, float] = {}
_errors: dict[str, str] = {}      # latest error per key (shown in Settings)
_names: dict[str, str | dict] = {}  # where the trailer is shown, "Utvalt · Dune" or {"sv": ..., "en": ...}
_sem: asyncio.Semaphore | None = None
_tasks: set[asyncio.Task] = set()
_order: list[str] = []            # _current in display order
_durations: dict[str, float] = {}  # how many seconds the download took (shown in Settings)
_title_keys: list[str] = []       # trailers fetched from the title page, most recent first
MAX_TITLE_KEYS = 10               # this many of them are shown in Settings


def is_valid(key: str | None) -> bool:
    return bool(key) and bool(KEY_RE.match(key))


def file_path(key: str) -> Path:
    return FOLDER / f"{key}.mp4"


def file_ready(key: str | None) -> bool:
    return is_valid(key) and file_path(key).is_file()


def tool_available() -> bool:
    return os.path.isfile(YTDLP) and os.access(YTDLP, os.X_OK)


def info_path(key: str) -> Path:
    return FOLDER / f"{key}.json"


def info(key: str | None) -> dict | None:
    if not is_valid(key):
        return None
    try:
        return json.loads(info_path(key).read_text())
    except (OSError, ValueError):
        return None


def mark(cards: list[dict]) -> None:
    """Sets trailer_file (and start and crop when the file has been measured) on the cards."""
    for c in cards:
        c["trailer_file"] = file_ready(c.get("trailer"))
        i = info(c.get("trailer")) if c["trailer_file"] else None
        if i:
            c["trailer_start"] = i.get("start")
            # `storlek` is the old field name in .json files written before the translation.
            size = i.get("size") or i.get("storlek")
            if i.get("crop") and size:
                c["trailer_crop"] = [*i["crop"], *size]


def _should_fetch(key: str, now: float) -> bool:
    """Not fetched, not on its way and not recently failed."""
    return key not in _in_progress and not file_path(key).is_file() and now - _failed.get(key, 0) > RETRY_AFTER


def _start(coro) -> None:
    """Starts a background task and keeps a reference to it until it is done."""
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def prepare(keys: list[str | None], names: dict[str, str | dict] | None = None) -> None:
    """Fetches trailers in the background and cleans up afterwards. Does not wait."""
    valid = [k for k in dict.fromkeys(keys) if is_valid(k)]
    _current.clear()
    _current.update(valid)
    _order[:] = valid
    if names:
        _names.update({k: v for k, v in names.items() if k in _current})
    if not tool_available():
        return
    now = time.time()
    missing = [k for k in valid if _should_fetch(k, now)]
    _in_progress.update(missing)
    unmeasured = [k for k in valid if k not in missing and file_path(k).is_file() and not info_path(k).is_file()]
    _start(_round(missing, unmeasured))


def fetch_one(key: str | None, name: str | dict | None = None) -> None:
    """Fetches a trailer right away, ahead of the queue (title page). Does not wait, and does not
    affect what Featured and For You show."""
    if not is_valid(key):
        return
    assert key is not None
    if name:
        _names[key] = name
    if key in _title_keys:
        _title_keys.remove(key)
    _title_keys.insert(0, key)
    del _title_keys[MAX_TITLE_KEYS:]
    if not tool_available() or not _should_fetch(key, time.time()):
        return
    _in_progress.add(key)
    _start(_round([key], first=True))


def state(key: str | None) -> dict:
    """The state of a trailer: ready (with start), downloading, or neither."""
    if not is_valid(key):
        return {"ready": False, "downloading": False}
    out: dict = {"ready": file_ready(key), "downloading": key in _in_progress}
    if out["ready"]:
        out["start"] = (info(key) or {}).get("start")
    return out


async def _round(keys: list[str], unmeasured: list[str] | None = None, first: bool = False) -> None:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(CONCURRENCY)
    try:
        await asyncio.gather(*(_fetch(k, first) for k in keys), *(_measure(k) for k in unmeasured or []))
    finally:
        try:
            clean_up()
        except Exception:  # noqa: BLE001 – the cleanup must never bring anything else down
            log.exception("[mobile] Trailer cleanup failed")


async def _run(*argv: str, timeout: float, too_long: str) -> tuple[int | None, str]:
    """Runs a program and returns (exit code, stderr). Killed after `timeout` seconds."""
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(too_long)
    return proc.returncode, (err or b"").decode(errors="replace")


async def _fetch(key: str, first: bool = False) -> None:
    """first: does not wait for the queue (someone is waiting for exactly this one, on the title page)."""
    assert _sem is not None
    async with (contextlib.nullcontext() if first else _sem):
        began = time.monotonic()
        try:
            FOLDER.mkdir(parents=True, exist_ok=True)
            tmp = FOLDER / f".tmp-{key}"
            code, err = await _run(
                YTDLP,
                "--js-runtimes", "node",
                "--no-playlist", "--no-progress", "--quiet", "--no-warnings",
                "--no-cache-dir", "--no-mtime", "--no-part",
                "-f", FORMAT,
                "--merge-output-format", "mp4",
                # Playback can start before the whole file has arrived.
                "--postprocessor-args", "ffmpeg:-movflags +faststart",
                "--max-filesize", "150M",
                "-o", f"{tmp}.%(ext)s",
                f"https://www.youtube.com/watch?v={key}",
                # The error text is shown in Settings; error_text() translates it to English.
                timeout=TIMEOUT, too_long=TOO_LONG,
            )
            done = Path(f"{tmp}.mp4")
            if code != 0 or not done.is_file():
                raise RuntimeError(err.strip()[-300:] or f"{CODE} {code}")
            os.replace(done, file_path(key))
            _durations[key] = round(time.monotonic() - began, 1)
            _failed.pop(key, None)
            _errors.pop(key, None)
            await analyze(key)
        except Exception as e:  # noqa: BLE001
            _failed[key] = time.time()
            _errors[key] = str(e).removeprefix("ERROR: ")[:300]
            log.warning("[mobile] Trailer %s could not be fetched: %s", key, e)
            for rest in FOLDER.glob(f".tmp-{key}*"):
                rest.unlink(missing_ok=True)
        finally:
            _in_progress.discard(key)


# ── Measuring with ffmpeg ────────────────────────────────────────────────────

_RE_CROP = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_RE_SIZE = re.compile(r"Video:.*?, (\d{2,5})x(\d{2,5})[ ,\[]")
_RE_BLACK = re.compile(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)")


def parse_size(text: str) -> tuple[int, int] | None:
    m = _RE_SIZE.search(text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_crop(text: str, size: tuple[int, int] | None) -> list[int] | None:
    """The last crop= line (cropdetect with reset=0 gives the whole trailer's picture area).
    Unreasonable values, for example a nearly completely dark trailer, give None (then nothing
    is cropped)."""
    matches = _RE_CROP.findall(text)
    if not matches or not size:
        return None
    w, h, x, y = (int(v) for v in matches[-1])
    W, H = size
    if w <= 0 or h <= 0 or x + w > W or y + h > H or w * h < 0.5 * W * H:
        return None
    if w >= W - 4 and h >= H - 4:
        return None  # no borders to remove
    return [x, y, w, h]


def parse_black(text: str) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in _RE_BLACK.findall(text)]


def pick_start(black: list[tuple[float, float]], default: float = DEFAULT_START, cap: float = MAX_START) -> float:
    """Start after the last black transition within the first seconds (after the studio logos)."""
    ends = [b for a, b in black if b <= cap]
    return round(max(ends), 2) if ends else default


async def _ffmpeg(*argv: str) -> str:
    """Runs ffmpeg without an output file and returns stderr, where the filters write their measurements."""
    _, err = await _run(FFMPEG, "-hide_banner", "-nostats", *argv, "-an", "-f", "null", "-",
                        timeout=120, too_long="ffmpeg took too long")
    return err


async def analyze(key: str) -> dict | None:
    """Measures the picture area and the start point and saves them in {key}.json."""
    p = file_path(key)
    if not p.is_file():
        return None
    try:
        opening = await _ffmpeg("-t", str(MAX_START + 2), "-i", str(p), "-vf", "blackdetect=d=0.08:pix_th=0.10")
        start = pick_start(parse_black(opening))
        # The borders are measured after the studio logos (a logo can fill the whole picture).
        borders = await _ffmpeg("-ss", str(start + 0.5), "-skip_frame", "nokey", "-i", str(p),
                                "-vf", "cropdetect=limit=24:round=2:reset=0")
    except (OSError, RuntimeError) as e:
        log.warning("[mobile] Trailer %s could not be measured: %s", key, e)
        return None
    size = parse_size(borders) or parse_size(opening)
    out = {"start": start, "crop": parse_crop(borders, size), "size": list(size) if size else None}
    try:
        info_path(key).write_text(json.dumps(out))
    except OSError:
        return None
    return out


async def _measure(key: str) -> None:
    assert _sem is not None
    async with _sem:
        await analyze(key)


def clean_up(now: float | None = None) -> list[str]:
    """Removes old and too many files. Returns the names of what was removed."""
    if not FOLDER.is_dir():
        return []
    now = time.time() if now is None else now
    removed: list[str] = []
    files: list[tuple[float, int, Path]] = []
    for p in FOLDER.iterdir():
        if not p.is_file():
            continue
        if p.name.startswith(".tmp-"):
            if now - p.stat().st_mtime > PARTIAL_AGE and p.name[5:16] not in _in_progress:
                p.unlink(missing_ok=True)
                removed.append(p.name)
            continue
        if p.suffix != ".mp4":
            continue  # the .json files are cleaned up last, once it is clear which mp4s remain
        st = p.stat()
        if p.stem not in _current and p.stem not in _title_keys and now - st.st_mtime > MAX_AGE:
            p.unlink(missing_ok=True)
            removed.append(p.name)
            continue
        files.append((st.st_mtime, st.st_size, p))
    total = sum(s for _, s, _ in files)
    # Too much: oldest first, what is not shown before what is shown.
    for _, size, p in sorted(files, key=lambda f: (f[2].stem in _current, f[0])):
        if total <= MAX_BYTES:
            break
        p.unlink(missing_ok=True)
        removed.append(p.name)
        total -= size
    for j in FOLDER.glob("*.json"):
        if not file_path(j.stem).is_file():
            j.unlink(missing_ok=True)
    return removed


TOO_LONG = "tog för lång tid"
CODE = "kod"


def error_text(error: str, lang: str = "sv") -> str:
    """Our own error texts in my language (yt-dlp's own messages are shown as they are)."""
    if lang != "en":
        return error
    if error == TOO_LONG:
        return "took too long"
    if re.fullmatch(rf"{CODE} -?\d+", error):
        return "code" + error[len(CODE):]
    return error


def status(lang: str = "sv") -> dict:
    """The state of the trailers shown right now (Settings, For You · test)."""
    now = time.time()
    rows = []
    for k in [*_order, *(t for t in _title_keys if t not in _order)]:
        p = file_path(k)
        if p.is_file():
            st = "ready"
        elif k in _in_progress:
            st = "downloading"
        elif k in _failed:
            st = "failed"
        else:
            st = "queued"
        row = {"key": k, "name": resolve(_names.get(k, k), lang), "state": st}
        if st == "ready":
            row["mb"] = round(p.stat().st_size / 1024**2, 1)
            if k in _durations:
                row["seconds"] = _durations[k]
        if st == "failed":
            row["error"] = error_text(_errors.get(k, ""), lang)
            row["retry_in_min"] = max(0, round((_failed[k] + RETRY_AFTER - now) / 60))
        rows.append(row)
    folder_mb = round(sum(p.stat().st_size for p in FOLDER.glob("*.mp4")) / 1024**2) if FOLDER.is_dir() else 0
    return {"tool_available": tool_available(), "folder_mb": folder_mb, "cap_mb": round(MAX_BYTES / 1024**2), "trailers": rows}


@router.get("/trailer-status")
async def trailer_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    return status(await user_language(db, current_user.id))


@router.get("/trailer-state/{key}")
async def trailer_state(key: str, current_user: User = Depends(get_current_user_or_api_key)):
    return state(key)


@router.get("/trailer-files/{name}")
async def trailer_file(name: str, current_user: User = Depends(get_current_user_or_api_key)):
    key = name.removesuffix(".mp4")
    if not is_valid(key):
        raise HTTPException(status_code=404)
    p = file_path(key)
    if not p.is_file():
        raise HTTPException(status_code=404)
    try:
        os.utime(p)  # in use: counts as new during cleanup
    except OSError:
        pass
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})
