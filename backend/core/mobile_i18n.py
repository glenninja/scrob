"""Scrob Mobile – the app's language (Swedish or English). Fork-owned file.

The language is chosen in Settings and stored in preferences["mobile"]["language"].
The frontend keeps a copy in the cookie mobile_lang; the backend reads preferences,
so that push notifications (which have no request from the app) use it too.
"""
from __future__ import annotations

LANGUAGES = ("sv", "en")
DEFAULT = "sv"


def language_of(mobile: dict | None) -> str:
    """The language in preferences["mobile"]; Swedish if none is chosen."""
    v = (mobile or {}).get("language")
    return v if v in LANGUAGES else DEFAULT


def pick(lang: str, sv: str, en: str) -> str:
    """The Swedish or the English text."""
    return en if lang == "en" else sv


async def user_language(db, user_id: int) -> str:
    """The user's language, read from the database."""
    from routers.mobile_home import _read_mobile, _settings
    return language_of(_read_mobile(await _settings(db, user_id)))


# ── Helpers for text in both languages ───────────────────────────────────────
# Text that is saved (the For You stack and Featured in preferences, the lists in the memory
# cache) is built in both languages as {"sv": ..., "en": ...} and resolved with localize() when
# it is sent, so that changing the language never shows saved text in the wrong language.

MONTHS_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def both(fn, *args, **kwargs) -> dict:
    """{"sv": fn(..., lang="sv"), "en": fn(..., lang="en")}."""
    return {lang: fn(*args, **kwargs, lang=lang) for lang in LANGUAGES}


def is_bilingual(v) -> bool:
    return isinstance(v, dict) and set(v) == set(LANGUAGES)


def resolve(v, lang: str):
    """The value in `lang` if it is bilingual, otherwise the value as it is."""
    return v[lang if lang in LANGUAGES else DEFAULT] if is_bilingual(v) else v


def localize(card: dict, lang: str, fields: tuple[str, ...]) -> dict:
    """A copy of the card with the bilingual fields resolved to `lang`."""
    out = dict(card)
    for f in fields:
        if f in out:
            out[f] = resolve(out[f], lang)
    return out
