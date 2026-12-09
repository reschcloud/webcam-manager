# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import TLS_FTPHandler
from pyftpdlib.servers import FTPServer

from app.imaging import make_placeholder
from app.transfers.protocols import DestinationRuntime
from app.transfers.protocols import test_remote as run_test_remote

pytestmark = pytest.mark.protocol


def _certificate(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC))
        .not_valid_after(datetime(2035, 1, 1, tzinfo=UTC))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture()
def ftps_server(tmp_path: Path):
    cert_path, key_path = _certificate(tmp_path)
    ftp_root = tmp_path / "ftp"
    ftp_root.mkdir()

    handler = TLS_FTPHandler
    handler.certfile = str(cert_path)
    handler.keyfile = str(key_path)
    authorizer = DummyAuthorizer()
    authorizer.add_user("test", "testpass", str(ftp_root), perm="elradfmwMT")
    handler.authorizer = authorizer
    handler.passive_ports = range(61000, 61010)

    server = FTPServer(("127.0.0.1", 0), handler)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"timeout": 0.1}, daemon=True)
    thread.start()
    try:
        yield port, ftp_root
    finally:
        server.close_all()
        thread.join(timeout=5)


def test_ftps_explicit_password_upload(ftps_server):
    port, ftp_root = ftps_server
    runtime = DestinationRuntime(
        id=0,
        name="test-ftps",
        protocol="ftps",
        ftps_mode="explicit",
        host="127.0.0.1",
        port=port,
        username="test",
        auth_type="password",
        password="testpass",
        private_key=None,
        key_passphrase=None,
        base_dir="/",
        passive=True,
        verify_tls=False,
        strict_host_key=False,
        host_key_fingerprint=None,
        atomic_upload=True,
        upload_mode="immediate",
        upload_interval_seconds=300,
        max_batch_size=10,
        max_attempts=3,
        max_age_hours=24,
        failure_threshold=1,
    )
    payload = make_placeholder("ftps test", datetime(2026, 1, 1))
    assert run_test_remote(runtime, payload) is None
    assert list(ftp_root.iterdir()) == []
