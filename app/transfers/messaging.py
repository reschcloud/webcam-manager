# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Email and Telegram destinations: send an image as a message, not as a file.

The access to the server (SMTP server, Telegram bot token) comes from the notification settings. A
destination has only its recipients. The queue gets an image for these destinations only at the send
time (see ``queue.start_message_run``).
"""

from __future__ import annotations

import re
from email.message import EmailMessage

import httpx

from ..config import Settings
from .protocols import DestinationRuntime, PermanentUploadError, RemoteClient, UploadError

MESSAGE_PROTOCOLS = frozenset({"email", "telegram"})

# Limit of Telegram sendPhoto. A larger image goes as a document.
TELEGRAM_PHOTO_LIMIT = 10 * 1024 * 1024
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_CHAT_ID = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,31})$")


def is_message_protocol(protocol: str) -> bool:
    return protocol in MESSAGE_PROTOCOLS


def invalid_recipients(protocol: str, recipients: list[str]) -> list[str]:
    pattern = _EMAIL if protocol == "email" else _CHAT_ID
    return [item for item in recipients if not pattern.match(item)]


def _load_config(settings: Settings):
    # Read the settings in a separate short session. No transaction stays open while the server
    # connects to the SMTP server or to Telegram.
    from ..db import SessionLocal
    from ..notify import load_config

    with SessionLocal() as db:
        return load_config(db, settings)


def resolve_recipients(runtime: DestinationRuntime, config) -> list[str]:
    from ..notify import split_list

    own = split_list(runtime.recipients)
    if own:
        return own
    return list(config.smtp_to if runtime.protocol == "email" else config.telegram_chat_ids)


class MessageClient(RemoteClient):
    """A RemoteClient that sends one message for each image as its "upload"."""

    def ensure_dir(self, path: str) -> None:  # no folders for messages
        return

    def upload(self, data: bytes, remote_path: str, atomic: bool = True) -> None:
        self.send_image(data, remote_path, "image.jpg")

    def send_image(self, data: bytes, caption: str, filename: str) -> None:
        raise NotImplementedError

    def delete(self, remote_path: str) -> None:  # messages cannot be deleted
        return


class EmailClient(MessageClient):
    def __init__(self, runtime: DestinationRuntime, settings: Settings, timeout: int) -> None:
        super().__init__()
        from ..notify import open_smtp, smtp_sender

        config = _load_config(settings)
        if not config.smtp_host:
            raise PermanentUploadError("SMTP is not configured; set it up under Settings")
        self._recipients = resolve_recipients(runtime, config)
        if not self._recipients:
            raise PermanentUploadError("no email recipients configured")
        self._sender = smtp_sender(config)
        try:
            # One SMTP session for each batch, as one connection for each batch of files.
            self._server = open_smtp(config, timeout)
        except Exception as exc:
            raise UploadError(f"SMTP connection failed: {type(exc).__name__}: {exc}") from exc

    def send_image(self, data: bytes, caption: str, filename: str) -> None:
        message = EmailMessage()
        message["Subject"] = f"[Webcam Manager] {caption}"
        message["From"] = self._sender
        message["To"] = ", ".join(self._recipients)
        message.set_content(caption)
        message.add_attachment(data, maintype="image", subtype="jpeg", filename=filename)
        try:
            self._server.send_message(message)
        except Exception as exc:
            raise UploadError(f"sending email failed: {type(exc).__name__}: {exc}") from exc

    def close(self) -> None:
        try:
            self._server.quit()
        except Exception:
            try:
                self._server.close()
            except Exception:
                pass


class TelegramClient(MessageClient):
    def __init__(self, runtime: DestinationRuntime, settings: Settings, timeout: int) -> None:
        super().__init__()
        config = _load_config(settings)
        if config.telegram_error:
            # The images wait until the operator corrects the key or the token.
            raise UploadError(config.telegram_error)
        if not config.telegram_token:
            raise PermanentUploadError("Telegram is not set up. Set it up in Settings")
        self._token = config.telegram_token
        self._chat_ids = resolve_recipients(runtime, config)
        if not self._chat_ids:
            raise PermanentUploadError("no Telegram chat IDs configured")
        self._http = httpx.Client(timeout=timeout)

    def _redact(self, text: str) -> str:
        return text.replace(self._token, "***")

    def send_image(self, data: bytes, caption: str, filename: str) -> None:
        if len(data) <= TELEGRAM_PHOTO_LIMIT:
            method, field = "sendPhoto", "photo"
        else:
            method, field = "sendDocument", "document"
        errors: list[str] = []
        permanent = True
        for chat_id in self._chat_ids:
            try:
                response = self._http.post(
                    f"https://api.telegram.org/bot{self._token}/{method}",
                    data={"chat_id": chat_id, "caption": caption[:1024]},
                    files={field: (filename, data, "image/jpeg")},
                )
            except Exception as exc:
                permanent = False
                errors.append(f"{chat_id}: {type(exc).__name__}: {self._redact(str(exc))}")
                continue
            if response.status_code == 200:
                continue
            # 400/401/403/404 mean an incorrect token or chat. A retry does not help.
            if response.status_code not in (400, 401, 403, 404):
                permanent = False
            errors.append(f"{chat_id}: HTTP {response.status_code}{_description(response)}")
        if errors:
            text = "Telegram: " + "; ".join(errors)
            raise PermanentUploadError(text) if permanent else UploadError(text)

    def close(self) -> None:
        self._http.close()


def _description(response: httpx.Response) -> str:
    try:
        description = response.json().get("description")
    except Exception:
        return ""
    return f" ({str(description)[:200]})" if description else ""


def open_message_client(
    runtime: DestinationRuntime, settings: Settings, timeout: int = 30
) -> MessageClient:
    if runtime.protocol == "email":
        return EmailClient(runtime, settings, timeout)
    if runtime.protocol == "telegram":
        return TelegramClient(runtime, settings, timeout)
    raise UploadError(f"unsupported message protocol {runtime.protocol!r}")
