# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import tlscheck
from app.config import get_settings
from app.models import Event


def _write_certificate(path: Path, not_after: dt.datetime) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_after - dt.timedelta(days=400))
        .not_valid_after(not_after)
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


@pytest.fixture
def tls_settings(tmp_path):
    settings = get_settings().model_copy(
        update={"tls_mode": "custom", "ssl_certfile": tmp_path / "server.crt"}
    )
    yield settings
    tlscheck.remember_served_certificate(settings.model_copy(update={"tls_mode": "off"}))


def test_warns_once_before_expiry_and_reports_renewal(db, tls_settings):
    now = dt.datetime.now(dt.UTC)
    _write_certificate(tls_settings.ssl_certfile, now + dt.timedelta(days=10))
    tlscheck.remember_served_certificate(tls_settings)

    first = tlscheck.check_tls_certificate(tls_settings)
    second = tlscheck.check_tls_certificate(tls_settings)
    assert len(first) == 1 and second == []
    event = db.get(Event, first[0])
    assert event is not None and event.kind == "tls_expiring"
    assert "restart the container" in event.message

    # A renewed file only counts once it is served, i.e. after a restart.
    _write_certificate(tls_settings.ssl_certfile, now + dt.timedelta(days=300))
    assert tlscheck.check_tls_certificate(tls_settings) == []
    tlscheck.remember_served_certificate(tls_settings)
    renewed = tlscheck.check_tls_certificate(tls_settings)
    assert len(renewed) == 1
    event = db.get(Event, renewed[0])
    assert event is not None and event.kind == "tls_renewed"


def test_valid_certificate_and_tls_off_raise_nothing(db, tls_settings):
    now = dt.datetime.now(dt.UTC)
    _write_certificate(tls_settings.ssl_certfile, now + dt.timedelta(days=300))
    tlscheck.remember_served_certificate(tls_settings)
    assert tlscheck.check_tls_certificate(tls_settings) == []

    tlscheck.remember_served_certificate(tls_settings.model_copy(update={"tls_mode": "off"}))
    assert tlscheck.served_expiry() is None
    assert tlscheck.check_tls_certificate(tls_settings) == []
