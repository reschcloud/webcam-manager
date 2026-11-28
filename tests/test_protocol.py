from __future__ import annotations

import os
from datetime import datetime

import pytest

from app.imaging import make_placeholder
from app.transfers.protocols import DestinationRuntime
from app.transfers.protocols import test_remote as run_test_remote

pytestmark = pytest.mark.protocol


def _runtime(protocol: str, port: int, base_dir: str) -> DestinationRuntime:
    return DestinationRuntime(
        id=0,
        name=f"test-{protocol}",
        protocol=protocol,
        ftps_mode="explicit",
        host="127.0.0.1",
        port=port,
        username="test",
        auth_type="password",
        password="testpass",
        private_key=None,
        key_passphrase=None,
        base_dir=base_dir,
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


def test_sftp_password_upload():
    port = os.environ.get("WCM_TEST_SFTP_PORT")
    if not port:
        pytest.skip("WCM_TEST_SFTP_PORT is not set")
    # atmoz/sftp chroots the user to its home; the path is relative to that jail.
    runtime = _runtime("sftp", int(port), "/upload")
    payload = make_placeholder("sftp test", datetime(2026, 1, 1))
    assert run_test_remote(runtime, payload) is not None


def test_scp_password_upload():
    port = os.environ.get("WCM_TEST_SCP_PORT")
    if not port:
        pytest.skip("WCM_TEST_SCP_PORT is not set")
    runtime = _runtime("scp", int(port), "/config")
    payload = make_placeholder("scp test", datetime(2026, 1, 1))
    assert run_test_remote(runtime, payload) is not None


def test_ftps_password_upload():
    port = os.environ.get("WCM_TEST_FTPS_PORT")
    if not port:
        pytest.skip("WCM_TEST_FTPS_PORT is not set")
    runtime = _runtime("ftps", int(port), "/upload")
    payload = make_placeholder("ftps test", datetime(2026, 1, 1))
    assert run_test_remote(runtime, payload) is not None
