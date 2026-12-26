# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""German and English for the GUI (ADR 0034).

The English text is the message id: ``t("Save settings")``. ``app/locales/de.json`` maps each
id to German; English needs no file. ``tests/test_i18n.py`` checks that every id used in
the templates, the Python code and ``app.js`` has a German text, that no German entry is
unused and that both use the same ``{placeholders}``.

The language of a request: the cookie ``wcm_lang`` (set in Settings → Appearance), else the
browser's ``Accept-Language``, else English. The middleware in ``app/main.py`` stores it in
a context variable, so ``t()`` works in routes, templates and error handlers alike.
"""

from __future__ import annotations

import json
from contextvars import ContextVar, Token
from datetime import datetime
from functools import lru_cache
from pathlib import Path

LANGUAGES: dict[str, str] = {"en": "English", "de": "Deutsch"}
DEFAULT_LANGUAGE = "en"
COOKIE = "wcm_lang"
COOKIE_MAX_AGE = 365 * 24 * 3600
LOCALE_DIR = Path(__file__).parent / "locales"

_current: ContextVar[str] = ContextVar("wcm_language", default=DEFAULT_LANGUAGE)


@lru_cache
def catalog(language: str) -> dict[str, str]:
    if language == DEFAULT_LANGUAGE or language not in LANGUAGES:
        return {}
    return json.loads((LOCALE_DIR / f"{language}.json").read_text(encoding="utf-8"))


def current() -> str:
    return _current.get()


def activate(language: str) -> Token[str]:
    return _current.set(language if language in LANGUAGES else DEFAULT_LANGUAGE)


def deactivate(token: Token[str]) -> None:
    _current.reset(token)


def t(message: str, /, **params: object) -> str:
    """The message in the current language, with ``{placeholders}`` filled in."""
    text = catalog(current()).get(message, message)
    return text.format(**params) if params else text


def N_(message: str, /) -> str:
    """Mark a text for translation without translating it now (module-level constants).
    Translate it with ``t()`` where it is shown."""
    return message


def negotiate(preference: str | None, accept_language: str | None) -> str:
    """The language for a request: explicit preference, else the browser's, else English."""
    if preference in LANGUAGES:
        return preference
    best, best_q = DEFAULT_LANGUAGE, 0.0
    for position, part in enumerate((accept_language or "").split(",")):
        tag, _, q_part = part.strip().partition(";")
        code = tag.strip().lower().split("-")[0]
        if code not in LANGUAGES:
            continue
        try:
            q = float(q_part.strip().removeprefix("q=")) if q_part else 1.0
        except ValueError:
            q = 0.0
        # Earlier entries win ties, as the browser lists them in order of preference.
        q -= position * 1e-6
        if q > best_q:
            best, best_q = code, q
    return best


# ---------------------------------------------------------------- numbers and dates


def number(value: float, digits: int = 0) -> str:
    text = f"{value:,.{digits}f}"
    if current() == "de":
        text = text.replace(",", "\0").replace(".", ",").replace("\0", ".")
    return text


def decimal(value: float, max_digits: int = 2) -> str:
    """A short decimal without trailing zeros: 1.5 / 1,5."""
    text = f"{value:.{max_digits}f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") if current() == "de" else text


def date_short(value: datetime) -> str:
    return value.strftime("%d.%m.%Y" if current() == "de" else "%Y-%m-%d")


def datetime_short(value: datetime, *, seconds: bool = False) -> str:
    if current() == "de":
        return value.strftime("%d.%m.%Y %H:%M:%S" if seconds else "%d.%m.%Y %H:%M")
    return value.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")


def time_short(value: datetime) -> str:
    return value.strftime("%H:%M")


_MONTHS = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "de": (
        "Jan.",
        "Feb.",
        "März",
        "Apr.",
        "Mai",
        "Juni",
        "Juli",
        "Aug.",
        "Sep.",
        "Okt.",
        "Nov.",
        "Dez.",
    ),
}
_WEEKDAYS = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "de": ("Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So."),
}


def day_month(value: datetime, *, weekday: bool = False) -> str:
    """'3 Dec' / '3. Dez.', optionally with the weekday: 'Fri 3 Dec' / 'Fr. 3. Dez.'."""
    language = current() if current() in _MONTHS else DEFAULT_LANGUAGE
    month = _MONTHS[language][value.month - 1]
    text = f"{value.day}. {month}" if language == "de" else f"{value.day} {month}"
    if weekday:
        text = f"{_WEEKDAYS[language][value.weekday()]} {text}"
    return text


# Texts that app.js shows. base.html hands them over as JSON in the current language.
JS_MESSAGES: tuple[str, ...] = (
    "Header name",
    "Query parameter",
    "Enter IP / domain above.",
    "Enter the camera address and a path for this set first.",
    "Fetching snapshot…",
    "Your session has expired. Reload the page and sign in again.",
    "The page is out of date. Reload it and try again.",
    "The server did not return an image. Reload the page and try again.",
    "Test successful",
    "Test timed out.",
    "Snapshot test failed.",
    "Set {n}",
    "{name} copy",
    "Axis VAPIX: resolution and compression are per request. Higher compression means "
    "smaller/lower quality.",
    "Hikvision ISAPI: optional resolution, which many devices ignore. JPEG quality is "
    "configured on the device.",
    "Reolink Snap: channel is 0-based. Resolution and quality follow the main stream.",
    "Dahua snapshot follows the configured snapshot format; no per-request size or quality.",
    "Amcrest uses the Dahua CGI family: snapshot size/quality are device settings.",
    "Uniview LAPI: stream 0 = main, 1 = sub. Size/quality are device settings.",
    "Choose a brand to fill this set's path and parameters.",
    "Preset customized — changing resolution or compression no longer updates the path.",
    "Preview unavailable: {error}",
    "could not render remote paths",
    "Unsaved changes",
    "{name} captures every {interval}",
    ", random spread 0–{seconds} s",
    ", only between {from} and {until}",
    "1 day",
    "{n} days",
    "every {interval}",
    "This page is not current: the server does not answer. The page tries again.",
    "Passkeys work only with a domain name, not with an IP address.",
    "Passkeys work only over HTTPS with a valid certificate.",
    "This browser does not support passkeys.",
    "This device already has a passkey for Webcam Manager.",
    "Canceled, or there is no matching passkey.",
    "The passkey could not be used. Try again.",
)


def js_messages() -> dict[str, str]:
    return {message: t(message) for message in JS_MESSAGES}
