# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime

import paramiko
import pytest

from app.imaging import make_placeholder
from app.transfers.protocols import (
    DestinationRuntime,
    PinnedHostKeyPolicy,
    _install_host_key_policy,
)
from app.transfers.protocols import test_remote as run_test_remote

pytestmark = pytest.mark.protocol


class _FakeSSHClient:
    def __init__(self) -> None:
        self.host_keys = paramiko.HostKeys()
        self.policy: paramiko.MissingHostKeyPolicy | None = None

    def load_system_host_keys(self, path: str | None = None) -> None:
        pass

    def get_host_keys(self) -> paramiko.HostKeys:
        return self.host_keys

    def set_missing_host_key_policy(self, policy: paramiko.MissingHostKeyPolicy) -> None:
        self.policy = policy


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


def test_strict_sftp_pins_unknown_host_on_first_use():
    client = _FakeSSHClient()
    runtime = replace(_runtime("sftp", 22, "/"), strict_host_key=True, host="camera.local", port=22)

    policy = _install_host_key_policy(client, runtime)

    assert isinstance(policy, PinnedHostKeyPolicy)
    assert client.policy is policy


def test_strict_sftp_enforces_known_host():
    client = _FakeSSHClient()
    client.host_keys.add("camera.local", "ssh-rsa", object())
    runtime = replace(_runtime("sftp", 22, "/"), strict_host_key=True, host="camera.local", port=22)

    policy = _install_host_key_policy(client, runtime)

    assert policy is None
    assert isinstance(client.policy, paramiko.RejectPolicy)


def test_strict_sftp_enforces_known_host_with_custom_port():
    client = _FakeSSHClient()
    client.host_keys.add("[camera.local]:2222", "ssh-rsa", object())
    runtime = replace(
        _runtime("sftp", 2222, "/"), strict_host_key=True, host="camera.local", port=2222
    )

    policy = _install_host_key_policy(client, runtime)

    assert policy is None
    assert isinstance(client.policy, paramiko.RejectPolicy)


def test_non_strict_sftp_uses_tofu_policy():
    client = _FakeSSHClient()
    runtime = replace(
        _runtime("sftp", 22, "/"), strict_host_key=False, host="camera.local", port=22
    )

    policy = _install_host_key_policy(client, runtime)

    assert isinstance(policy, PinnedHostKeyPolicy)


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
