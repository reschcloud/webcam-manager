"""Warn before the served TLS certificate expires.

Uvicorn reads the certificate once at startup, so the expiry that matters is the
one of the certificate loaded then, not of the file on disk: a renewed custom
certificate is only served after a restart.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509

from . import appsettings
from .config import Settings
from .db import SessionLocal
from .models import Event
from .util import format_datetime, utcnow

log = logging.getLogger(__name__)

WARN_BEFORE = timedelta(days=30)
ACTIVE_KEY = "tls_expiring_active"

_served_expiry: datetime | None = None


def certificate_expiry(path: Path) -> datetime:
    """Naive UTC end of validity of the first certificate in a PEM file."""
    certificate = x509.load_pem_x509_certificate(path.read_bytes())
    return certificate.not_valid_after_utc.astimezone(UTC).replace(tzinfo=None)


def remember_served_certificate(settings: Settings) -> None:
    """Record the expiry of the certificate Uvicorn loaded (call at startup)."""
    global _served_expiry
    _served_expiry = None
    if settings.tls_mode == "off" or settings.ssl_certfile is None:
        return
    try:
        _served_expiry = certificate_expiry(Path(settings.ssl_certfile))
    except Exception:
        log.warning("cannot read the TLS certificate expiry", exc_info=True)


def served_expiry() -> datetime | None:
    return _served_expiry


def expires_soon(now: datetime | None = None) -> bool:
    if _served_expiry is None:
        return False
    return _served_expiry - (now or utcnow()) < WARN_BEFORE


def _advice(settings: Settings) -> str:
    if settings.tls_mode == "self-signed":
        return "Restart the container to generate a new self-signed certificate."
    return (
        "Replace the certificate file and restart the container; "
        "Webcam Manager reads it only at startup."
    )


def check_tls_certificate(settings: Settings) -> list[int]:
    """Raise a (notified) event when the served certificate nears expiry, and when renewed."""
    expiry = _served_expiry
    if expiry is None:
        return []
    now = utcnow()
    soon = expires_soon(now)
    event_ids: list[int] = []
    with SessionLocal() as db:
        active = appsettings.get_bool(db, ACTIVE_KEY)
        if soon and not active:
            appsettings.set_setting(db, ACTIVE_KEY, "true")
            if expiry <= now:
                when = f"expired on {format_datetime(expiry)}"
            else:
                when = f"expires on {format_datetime(expiry)}"
            event = Event(
                kind="tls_expiring",
                message=f"The TLS certificate {when}. {_advice(settings)}",
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        elif active and not soon:
            appsettings.set_setting(db, ACTIVE_KEY, "false")
            event = Event(
                kind="tls_renewed",
                message=f"The TLS certificate is valid until {format_datetime(expiry)}",
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        db.commit()
    if soon:
        log.warning("TLS certificate expires at %s UTC", expiry)
    return event_ids
