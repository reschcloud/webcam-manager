# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Give a warning before the TLS certificate in use expires.

Uvicorn reads the certificate only at startup. Thus, the important expiry is that of the certificate
from the startup, not of the file on the disk. The server uses a renewed custom certificate only
after a restart.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509

from . import appsettings
from .config import Settings
from .db import SessionLocal
from .eventtext import event_text
from .i18n import N_
from .models import Event
from .util import format_datetime, utcnow

log = logging.getLogger(__name__)

WARN_BEFORE = timedelta(days=30)
ACTIVE_KEY = "tls_expiring_active"

_served_expiry: datetime | None = None


def certificate_expiry(path: Path) -> datetime:
    """End of validity (naive UTC) of the first certificate in a PEM file."""
    certificate = x509.load_pem_x509_certificate(path.read_bytes())
    return certificate.not_valid_after_utc.astimezone(UTC).replace(tzinfo=None)


def remember_served_certificate(settings: Settings) -> None:
    """Record the expiry of the certificate that Uvicorn loaded (call it at startup)."""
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


_EXPIRING = {
    (True, True): N_(
        "The TLS certificate expired on {date}. Restart the container. It then makes a new "
        "self-signed certificate."
    ),
    (False, True): N_(
        "The TLS certificate expires on {date}. Restart the container. It then makes a new "
        "self-signed certificate."
    ),
    (True, False): N_(
        "The TLS certificate expired on {date}. Replace the certificate file, then restart the "
        "container. Webcam Manager reads the file only when it starts."
    ),
    (False, False): N_(
        "The TLS certificate expires on {date}. Replace the certificate file, then restart the "
        "container. Webcam Manager reads the file only when it starts."
    ),
}


def check_tls_certificate(settings: Settings) -> list[int]:
    """Make an event (with notification) when the certificate in use expires soon, and when it is
    renewed.
    """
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
            message_id = _EXPIRING[(expiry <= now, settings.tls_mode == "self-signed")]
            event = Event(
                kind="tls_expiring",
                **event_text(message_id, date=format_datetime(expiry)),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        elif active and not soon:
            appsettings.set_setting(db, ACTIVE_KEY, "false")
            event = Event(
                kind="tls_renewed",
                **event_text(
                    N_("The TLS certificate is valid until {date}"), date=format_datetime(expiry)
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        db.commit()
    if soon:
        log.warning("TLS certificate expires at %s UTC", expiry)
    return event_ids
