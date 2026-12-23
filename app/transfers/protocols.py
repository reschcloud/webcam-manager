# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import base64
import ftplib
import hashlib
import hmac
import io
import posixpath
import shlex
import smtplib
import socket
import ssl
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import paramiko
from scp import SCPClient

from ..config import Settings, get_settings
from ..crypto import decrypt


class UploadError(RuntimeError):
    pass


class PermanentUploadError(UploadError):
    pass


class LocalImageError(PermanentUploadError):
    """The local image is missing. This is not a problem of the destination."""


class ConnectionLostError(UploadError):
    """The connection is not usable any more. The other files of the batch cannot use it."""


# Slowest transfer that is still accepted. It limits the time for one file.
MIN_BYTES_PER_SECOND = 16 * 1024


@dataclass(frozen=True, slots=True)
class DestinationRuntime:
    id: int
    name: str
    protocol: str
    ftps_mode: str
    host: str
    port: int
    username: str
    auth_type: str
    password: str | None
    private_key: str | None
    key_passphrase: str | None
    base_dir: str
    passive: bool
    verify_tls: bool
    strict_host_key: bool
    host_key_fingerprint: str | None
    atomic_upload: bool
    upload_mode: str
    upload_interval_seconds: int
    max_batch_size: int
    max_attempts: int
    max_age_hours: int
    failure_threshold: int
    recipients: str = ""


def runtime_from_destination(destination, settings: Settings) -> DestinationRuntime:
    password = None
    private_key = None
    passphrase = None
    if destination.protocol in ("email", "telegram"):
        pass  # server access comes from the notification settings
    elif destination.auth_type == "password":
        password = decrypt(settings, destination.password_enc)
    else:
        private_key = decrypt(settings, destination.private_key_enc)
        passphrase = decrypt(settings, destination.key_passphrase_enc)
    return DestinationRuntime(
        id=destination.id,
        name=destination.name,
        protocol=destination.protocol,
        ftps_mode=destination.ftps_mode,
        host=destination.host,
        port=int(destination.port),
        username=destination.username,
        auth_type=destination.auth_type,
        password=password,
        private_key=private_key,
        key_passphrase=passphrase,
        base_dir=destination.base_dir,
        passive=bool(destination.passive),
        verify_tls=bool(destination.verify_tls),
        strict_host_key=bool(destination.strict_host_key),
        host_key_fingerprint=destination.host_key_fingerprint,
        atomic_upload=bool(destination.atomic_upload),
        upload_mode=destination.upload_mode,
        upload_interval_seconds=int(destination.upload_interval_seconds),
        max_batch_size=int(destination.max_batch_size),
        max_attempts=int(destination.max_attempts),
        max_age_hours=int(destination.max_age_hours),
        failure_threshold=int(destination.failure_threshold),
        recipients=destination.recipients or "",
    )


def fingerprint_key(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


class PinnedHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    """Trust on first use: accept and record a key. After that, accept only the same key."""

    def __init__(self, expected: str | None) -> None:
        self.expected = expected
        self.actual: str | None = None

    def missing_host_key(self, client, hostname, key) -> None:
        actual = fingerprint_key(key)
        if self.expected and not hmac.compare_digest(actual, self.expected):
            raise paramiko.SSHException(
                f"host key for {hostname} does not match the pinned fingerprint"
            )
        self.actual = actual


class RemoteClient:
    fingerprint: str | None = None

    def __init__(self) -> None:
        # Temporary files that the client could not remove. The worker tries again later.
        self.leftovers: list[str] = []

    def ensure_dir(self, path: str) -> None:
        raise NotImplementedError

    def upload(self, data: bytes, remote_path: str, atomic: bool = True) -> None:
        raise NotImplementedError

    def delete(self, remote_path: str) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def lost(self, exc: BaseException) -> bool:
        """True if the connection is not usable after this error (not only one file failed)."""
        cause: BaseException | None = exc
        while cause is not None:
            if isinstance(cause, _CONNECTION_ERRORS):
                return True
            if isinstance(cause, ftplib.error_temp) and str(cause).startswith("421"):
                return True  # the FTP server closes the connection
            cause = cause.__cause__
        return False


_CONNECTION_ERRORS = (
    ConnectionLostError,
    ConnectionError,
    TimeoutError,
    EOFError,
    ssl.SSLError,
    paramiko.SSHException,
    smtplib.SMTPServerDisconnected,
    httpx.TransportError,
)


def _ssh_lost(ssh: paramiko.SSHClient) -> bool:
    transport = ssh.get_transport()
    return transport is None or not transport.is_active()


class _ReusingFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS that uses the TLS session of the control connection again for data connections.

    Many vsftpd and ProFTPD configurations need this (require_ssl_reuse=YES).
    """

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if getattr(self, "_prot_p", False):
            session = getattr(self.sock, "session", None)
            try:
                conn = self.context.wrap_socket(conn, server_hostname=self.host, session=session)
            except (TypeError, ssl.SSLError):
                conn = self.context.wrap_socket(conn, server_hostname=self.host)
        return conn, size


class _ImplicitFTP_TLS(_ReusingFTP_TLS):
    """Implicit FTPS: TLS starts immediately after the TCP connection."""

    def connect(self, host="", port=0, timeout=-999, source_address=None):
        if host:
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        self.sock = socket.create_connection(
            (self.host, self.port), self.timeout, self.source_address
        )
        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
        self.af = self.sock.family
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def login(self, user="", passwd="", acct=""):
        return ftplib.FTP.login(self, user, passwd, acct)


class FtpsClient(RemoteClient):
    def __init__(self, runtime: DestinationRuntime, timeout: int) -> None:
        super().__init__()
        context = ssl.create_default_context()
        if not runtime.verify_tls:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        cls = _ImplicitFTP_TLS if runtime.ftps_mode == "implicit" else _ReusingFTP_TLS
        self._ftp = cls(context=context, timeout=timeout)
        self._ftp.encoding = "utf-8"
        self._dirs: set[str] = set()
        try:
            self._ftp.connect(runtime.host, runtime.port, timeout)
            self._ftp.login(runtime.username, runtime.password or "")
            self._ftp.prot_p()
            self._ftp.set_pasv(runtime.passive)
        except Exception as exc:
            self.close()
            raise UploadError(f"FTPS connection failed: {exc}") from exc

    def _cwd(self, directory: str) -> None:
        self._ftp.cwd("/")
        for part in directory.split("/"):
            if not part:
                continue
            try:
                self._ftp.cwd(part)
            except ftplib.error_perm:
                if directory not in self._dirs:
                    try:
                        self._ftp.mkd(part)
                    except ftplib.error_perm:
                        pass
                    self._ftp.cwd(part)
        self._dirs.add(directory)

    def ensure_dir(self, path: str) -> None:
        self._cwd(posixpath.normpath(path))

    def upload(self, data: bytes, remote_path: str, atomic: bool = True) -> None:
        directory, filename = posixpath.split(remote_path)
        try:
            self._cwd(directory)
            if not atomic:
                self._ftp.storbinary(f"STOR {filename}", io.BytesIO(data))
                return
            temp = f".{filename}.{uuid.uuid4().hex}.wcm-part"
            try:
                self._ftp.storbinary(f"STOR {temp}", io.BytesIO(data))
                try:
                    self._ftp.rename(temp, filename)
                except ftplib.error_perm as exc:
                    # Do not delete the existing file if the rename fails. A second failure
                    # would remove the last good image on the server.
                    raise UploadError(
                        "FTPS server refused to replace the existing file; "
                        "use non-atomic upload for this destination"
                    ) from exc
            except Exception:
                try:
                    self._ftp.delete(temp)
                except Exception:
                    self.leftovers.append(posixpath.join(directory, temp))
                raise
        except Exception as exc:
            raise UploadError(f"FTPS upload failed for {remote_path}: {exc}") from exc

    def delete(self, remote_path: str) -> None:
        try:
            self._ftp.delete(remote_path)
        except ftplib.error_perm:
            pass

    def close(self) -> None:
        try:
            self._ftp.quit()
        except Exception:
            try:
                self._ftp.close()
            except Exception:
                pass


def _load_private_key(material: str, passphrase: str | None) -> paramiko.PKey:
    errors: list[str] = []
    for cls in (paramiko.RSAKey, paramiko.ECDSAKey, paramiko.Ed25519Key):
        try:
            return cls.from_private_key(io.StringIO(material), password=passphrase or None)
        except Exception as exc:  # each class raises different parser errors
            errors.append(f"{cls.__name__}: {exc}")
    raise UploadError("unsupported or invalid SSH private key (" + "; ".join(errors) + ")")


@contextmanager
def _deadline(ssh: paramiko.SSHClient, seconds: float) -> Iterator[None]:
    """Close the SSH connection if the block takes longer than ``seconds``.

    paramiko waits without a timeout for the answer to a channel request (``open_sftp``,
    ``exec_command``). A server that accepts the sign-in but never answers would block the
    worker, its destination and an upload slot forever. Closing the connection ends the wait.
    """
    expired = threading.Event()

    def close() -> None:
        expired.set()
        ssh.close()

    timer = threading.Timer(seconds, close)
    timer.daemon = True
    timer.start()
    try:
        yield
    except Exception as exc:
        if expired.is_set():
            raise ConnectionLostError(f"the SSH server did not answer in {seconds:.0f} s") from exc
        raise
    finally:
        timer.cancel()


def _transfer_seconds(size: int, timeout: int) -> float:
    return timeout * 3 + size / MIN_BYTES_PER_SECOND


def _known_host(client: paramiko.SSHClient, hostname: str, port: int) -> bool:
    lookup = hostname if port == 22 else f"[{hostname}]:{port}"
    return client.get_host_keys().lookup(lookup) is not None


def _install_host_key_policy(
    client: paramiko.SSHClient, runtime: DestinationRuntime
) -> PinnedHostKeyPolicy | None:
    """Strict mode uses known_hosts. It also keeps the key of an unknown host from the first
    connection.
    """
    if runtime.strict_host_key:
        known_hosts = get_settings().known_hosts
        if known_hosts and known_hosts.exists():
            client.load_system_host_keys(str(known_hosts))
        else:
            client.load_system_host_keys()
        if _known_host(client, runtime.host, runtime.port):
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            return None

    policy = PinnedHostKeyPolicy(runtime.host_key_fingerprint)
    client.set_missing_host_key_policy(policy)
    return policy


def _open_ssh(runtime: DestinationRuntime, timeout: int) -> tuple[paramiko.SSHClient, str | None]:
    client = paramiko.SSHClient()
    policy = _install_host_key_policy(client, runtime)

    kwargs: dict = {
        "hostname": runtime.host,
        "port": runtime.port,
        "username": runtime.username,
        "timeout": timeout,
        "banner_timeout": timeout,
        "auth_timeout": timeout,
        "allow_agent": False,
        "look_for_keys": False,
    }
    if runtime.auth_type == "key":
        if not runtime.private_key:
            raise UploadError("SSH key authentication selected but no private key is stored")
        kwargs["pkey"] = _load_private_key(runtime.private_key, runtime.key_passphrase)
    else:
        kwargs["password"] = runtime.password or ""
    try:
        client.connect(**kwargs)
        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
    except Exception as exc:
        client.close()
        raise UploadError(f"SSH connection to {runtime.host} failed: {exc}") from exc

    if policy is not None:
        fingerprint = policy.actual
    else:
        transport = client.get_transport()
        fingerprint = fingerprint_key(transport.get_remote_server_key()) if transport else None
    return client, fingerprint


def _sftp_mkdirs(sftp: paramiko.SFTPClient, path: str) -> None:
    current = "/"
    for part in path.split("/"):
        if not part:
            continue
        current = posixpath.join(current, part)
        try:
            sftp.stat(current)
        except OSError:
            sftp.mkdir(current)


class SftpClient(RemoteClient):
    def __init__(self, runtime: DestinationRuntime, timeout: int) -> None:
        super().__init__()
        self._ssh, self.fingerprint = _open_ssh(runtime, timeout)
        try:
            with _deadline(self._ssh, timeout):
                self._sftp = self._ssh.open_sftp()
            channel = self._sftp.get_channel()
            if channel is not None:
                channel.settimeout(timeout)
        except Exception:
            self._ssh.close()
            raise
        self._dirs: set[str] = set()

    def lost(self, exc: BaseException) -> bool:
        return _ssh_lost(self._ssh) or super().lost(exc)

    def ensure_dir(self, path: str) -> None:
        directory = posixpath.normpath(path)
        if directory in self._dirs:
            return
        _sftp_mkdirs(self._sftp, directory)
        self._dirs.add(directory)

    def upload(self, data: bytes, remote_path: str, atomic: bool = True) -> None:
        directory, filename = posixpath.split(remote_path)
        self.ensure_dir(directory or "/")
        if not atomic:
            self._sftp.putfo(io.BytesIO(data), remote_path, confirm=True)
            return
        temp = posixpath.join(directory, f".{filename}.{uuid.uuid4().hex}.wcm-part")
        try:
            self._sftp.putfo(io.BytesIO(data), temp, confirm=True)
            try:
                self._sftp.posix_rename(temp, remote_path)
            except OSError:
                self._sftp.rename(temp, remote_path)
        except Exception:
            try:
                self._sftp.remove(temp)
            except FileNotFoundError:
                pass
            except Exception:
                self.leftovers.append(temp)
            raise

    def delete(self, remote_path: str) -> None:
        try:
            self._sftp.remove(remote_path)
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._sftp.close()
        finally:
            self._ssh.close()


class ScpClient(RemoteClient):
    def __init__(self, runtime: DestinationRuntime, timeout: int) -> None:
        super().__init__()
        self._timeout = timeout
        self._ssh, self.fingerprint = _open_ssh(runtime, timeout)
        self._dirs: set[str] = set()

    def lost(self, exc: BaseException) -> bool:
        return _ssh_lost(self._ssh) or super().lost(exc)

    def _exec(self, command: str) -> None:
        with _deadline(self._ssh, self._timeout):
            _stdin, stdout, stderr = self._ssh.exec_command(command, timeout=self._timeout)
        channel = stdout.channel
        channel.settimeout(self._timeout)
        # recv_exit_status() waits without a timeout. A remote command that stops on a defective
        # file system would block the worker thread.
        if not channel.status_event.wait(self._timeout):
            channel.close()
            raise UploadError(f"remote command timed out after {self._timeout}s")
        status = channel.recv_exit_status()
        error = stderr.read().decode("utf-8", "replace").strip()
        if status != 0:
            raise UploadError(error or f"remote command failed: {command}")

    def _put(self, scp: SCPClient, data: bytes, remote_path: str) -> None:
        # SCPClient opens its own channel, so the wait for the answer is inside putfo().
        with _deadline(self._ssh, _transfer_seconds(len(data), self._timeout)):
            scp.putfo(io.BytesIO(data), remote_path)

    def ensure_dir(self, path: str) -> None:
        directory = posixpath.normpath(path)
        if directory in self._dirs:
            return
        self._exec(f"mkdir -p -- {shlex.quote(directory)}")
        self._dirs.add(directory)

    def upload(self, data: bytes, remote_path: str, atomic: bool = True) -> None:
        directory, filename = posixpath.split(remote_path)
        self.ensure_dir(directory or "/")
        transport = self._ssh.get_transport()
        if transport is None:
            raise UploadError("SSH transport is not available")
        scp = SCPClient(transport, socket_timeout=self._timeout)
        try:
            if not atomic:
                self._put(scp, data, remote_path)
                return
            temp = posixpath.join(directory, f".{filename}.{uuid.uuid4().hex}.wcm-part")
            try:
                self._put(scp, data, temp)
                self._exec(f"mv -f -- {shlex.quote(temp)} {shlex.quote(remote_path)}")
            except Exception:
                try:
                    self._exec(f"rm -f -- {shlex.quote(temp)}")
                except Exception:
                    self.leftovers.append(temp)
                raise
        finally:
            scp.close()

    def delete(self, remote_path: str) -> None:
        try:
            self._exec(f"rm -f -- {shlex.quote(remote_path)}")
        except UploadError:
            pass

    def close(self) -> None:
        self._ssh.close()


def open_remote_client(runtime: DestinationRuntime, timeout: int = 30) -> RemoteClient:
    if runtime.protocol in ("email", "telegram"):
        from .messaging import open_message_client

        return open_message_client(runtime, get_settings(), timeout)
    if runtime.protocol == "ftps":
        return FtpsClient(runtime, timeout)
    if runtime.protocol == "sftp":
        return SftpClient(runtime, timeout)
    if runtime.protocol == "scp":
        return ScpClient(runtime, timeout)
    raise UploadError(f"unsupported protocol {runtime.protocol!r}")


def test_remote(runtime: DestinationRuntime, payload: bytes, timeout: int = 20) -> str | None:
    client = open_remote_client(runtime, timeout)
    if runtime.protocol in ("email", "telegram"):
        from .messaging import MessageClient

        assert isinstance(client, MessageClient)
        try:
            client.send_image(
                payload, f"Connection test from Webcam Manager ({runtime.name})", "test.jpg"
            )
            return None
        finally:
            client.close()
    remote_path = posixpath.join(
        runtime.base_dir.rstrip("/") or "/", f".wcm-test-{uuid.uuid4().hex}.jpg"
    )
    started = time.perf_counter()
    try:
        client.upload(payload, remote_path, atomic=runtime.atomic_upload)
        client.delete(remote_path)
        if time.perf_counter() - started > timeout:
            raise UploadError("test upload exceeded the timeout")
        return client.fingerprint
    finally:
        client.close()


def read_local_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise PermanentUploadError(f"local snapshot file is missing: {path.name}") from exc
