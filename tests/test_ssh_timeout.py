# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""An SSH server that accepts the sign-in and then does not answer must not block a worker."""

from __future__ import annotations

import socket
import threading
import time

import paramiko
import pytest

from app.transfers import protocols


class SilentServer(paramiko.ServerInterface):
    def __init__(self, release: threading.Event) -> None:
        self.release = release

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_subsystem_request(self, channel, name):
        self.release.wait(30)
        return False

    def check_channel_exec_request(self, channel, command):
        self.release.wait(30)
        return False


@pytest.fixture()
def silent_server():
    release = threading.Event()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    key = paramiko.ECDSAKey.generate()
    transports: list[paramiko.Transport] = []

    def accept() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            transport = paramiko.Transport(connection)
            transport.add_server_key(key)
            transport.start_server(server=SilentServer(release))
            transports.append(transport)

    threading.Thread(target=accept, daemon=True).start()
    yield listener.getsockname()[1]
    release.set()
    listener.close()
    for transport in transports:
        transport.close()


def runtime(protocol: str, port: int) -> protocols.DestinationRuntime:
    return protocols.DestinationRuntime(
        id=1,
        name="silent",
        protocol=protocol,
        ftps_mode="explicit",
        host="127.0.0.1",
        port=port,
        username="u",
        auth_type="password",
        password="p",
        private_key=None,
        key_passphrase=None,
        base_dir="/x",
        passive=True,
        verify_tls=True,
        strict_host_key=False,
        host_key_fingerprint=None,
        atomic_upload=True,
        upload_mode="immediate",
        upload_interval_seconds=300,
        max_batch_size=50,
        max_attempts=10,
        max_age_hours=24,
        failure_threshold=2,
    )


@pytest.mark.parametrize("operation", ["sftp-open", "scp-exec", "scp-put"])
def test_silent_ssh_server_does_not_block(silent_server, monkeypatch, operation):
    monkeypatch.setattr(protocols, "_transfer_seconds", lambda _size, timeout: timeout)
    errors: list[Exception] = []

    def work() -> None:
        try:
            client = protocols.open_remote_client(runtime(operation[:4].strip("-"), port), 2)
            if operation == "scp-put":
                client._dirs.add("/x")
                client.upload(b"data", "/x/a.jpg", atomic=False)
            else:
                client.ensure_dir("/x")
        except Exception as exc:
            errors.append(exc)

    port = silent_server
    thread = threading.Thread(target=work, daemon=True)
    started = time.monotonic()
    thread.start()
    thread.join(15)
    assert not thread.is_alive(), "the client is still blocked"
    assert time.monotonic() - started < 12
    assert isinstance(errors[0], protocols.ConnectionLostError), errors
