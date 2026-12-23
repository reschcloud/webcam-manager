# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import html
import json
import logging
import smtplib
import ssl
import time
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import timedelta
from email.message import EmailMessage

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import appsettings
from .config import Settings
from .crypto import decrypt
from .db import SessionLocal
from .models import Camera, Event
from .util import format_datetime, utcnow

log = logging.getLogger(__name__)

TOGGLES = {
    "camera_offline": "notify_camera_offline",
    "camera_recovery": "notify_camera_recovery",
    "camera_stale": "notify_camera_stale",
    "destination_offline": "notify_destination_offline",
    "destination_recovery": "notify_destination_recovery",
    "fallback_failed": "notify_fallback_failed",
    "uploads_expired": "notify_uploads_expired",
    "disk_low": "notify_disk_low",
    "disk_recovery": "notify_disk_low",
    "tls_expiring": "notify_tls_expiring",
    "tls_renewed": "notify_tls_expiring",
}


@dataclass(slots=True)
class NotificationConfig:
    smtp_enabled: bool
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str | None
    smtp_from: str
    smtp_to: list[str]
    smtp_mode: str
    telegram_enabled: bool
    telegram_token: str | None
    telegram_chat_ids: list[str]
    # A stored secret that cannot be decrypted is an error, not an empty password.
    smtp_error: str | None = None
    telegram_error: str | None = None


class DeliveryError(RuntimeError):
    """A message was not sent. A permanent error stays the same with each attempt."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


def split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [
        part.strip()
        for part in value.replace(";", ",").replace("\n", ",").split(",")
        if part.strip()
    ]


def load_config(db: Session, settings: Settings) -> NotificationConfig:
    smtp_password = telegram_token = None
    smtp_error = telegram_error = None
    try:
        smtp_password = decrypt(settings, appsettings.get_setting(db, "smtp_password_enc"))
    except ValueError as exc:
        log.error("SMTP password: %s", exc)
        smtp_error = str(exc)
    try:
        telegram_token = decrypt(settings, appsettings.get_setting(db, "telegram_bot_token_enc"))
    except ValueError as exc:
        log.error("Telegram token: %s", exc)
        telegram_error = str(exc)
    return NotificationConfig(
        smtp_enabled=appsettings.get_bool(db, "smtp_enabled"),
        smtp_host=appsettings.get_setting(db, "smtp_host") or "",
        smtp_port=appsettings.get_int(db, "smtp_port", 587),
        smtp_user=appsettings.get_setting(db, "smtp_user") or "",
        smtp_password=smtp_password,
        smtp_from=appsettings.get_setting(db, "smtp_from") or "",
        smtp_to=split_list(appsettings.get_setting(db, "smtp_to")),
        smtp_mode=appsettings.get_setting(db, "smtp_mode") or "starttls",
        telegram_enabled=appsettings.get_bool(db, "telegram_enabled"),
        telegram_token=telegram_token,
        telegram_chat_ids=split_list(appsettings.get_setting(db, "telegram_chat_ids")),
        smtp_error=smtp_error,
        telegram_error=telegram_error,
    )


def _is_permanent(exc: Exception) -> bool:
    if isinstance(exc, DeliveryError):
        return exc.permanent
    # SMTP: 5xx is a final answer (for example, an incorrect password or an unknown sender).
    return isinstance(exc, smtplib.SMTPResponseException) and 500 <= exc.smtp_code < 600


def _with_retries(func, attempts: int = 3):
    last_error: Exception | None = None
    for index in range(attempts):
        try:
            return func()
        except Exception as exc:
            last_error = exc
            if _is_permanent(exc):
                break
            if index < attempts - 1:
                time.sleep(2**index)
    raise last_error  # type: ignore[misc]


def open_smtp(config: NotificationConfig, timeout: int = 20) -> smtplib.SMTP:
    """SMTP session after connection and sign-in (for notifications and email destinations)."""
    if not config.smtp_host:
        raise ValueError("SMTP host is required")
    if config.smtp_user and config.smtp_error:
        raise DeliveryError(config.smtp_error)
    context = ssl.create_default_context()
    if config.smtp_mode == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            config.smtp_host, config.smtp_port, timeout=timeout, context=context
        )
    else:
        server = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=timeout)
    try:
        if config.smtp_mode == "starttls":
            server.starttls(context=context)
        if config.smtp_user:
            server.login(config.smtp_user, config.smtp_password or "")
    except BaseException:
        server.close()
        raise
    return server


def smtp_sender(config: NotificationConfig) -> str:
    return config.smtp_from or config.smtp_user


def send_email(
    config: NotificationConfig, subject: str, body: str
) -> dict[str, tuple[int, bytes]] | None:
    """Send one message to all recipients. Return the recipients that the server refused."""
    if not config.smtp_host or not config.smtp_to:
        raise ValueError("SMTP host and recipients are required")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = smtp_sender(config)
    message["To"] = ", ".join(config.smtp_to)
    message.set_content(body)

    with open_smtp(config) as server:
        try:
            return server.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            return exc.recipients


STATUS_EMOJI = {
    "error": "❌",
    "warn": "⚠️",
    "ok": "✅",
    "info": "ℹ️",
}

EVENT_STATUS = {
    "camera_offline": "error",
    "camera_recovery": "ok",
    "camera_stale": "warn",
    "destination_offline": "error",
    "destination_recovery": "ok",
    "fallback_failed": "error",
    "uploads_expired": "error",
    "disk_low": "error",
    "disk_recovery": "ok",
    "tls_expiring": "warn",
    "tls_renewed": "ok",
    "notification_failed": "warn",
    "error": "error",
}


def format_telegram_message(status: str, message: str, timestamp: str) -> str:
    """Telegram HTML in the standard format: app name, status emoji, message, timestamp."""
    emoji = STATUS_EMOJI.get(status, STATUS_EMOJI["info"])
    return (
        "<b>Webcam Manager</b>\n\n"
        f"{emoji} {html.escape(message, quote=False)}\n\n"
        f"{html.escape(timestamp, quote=False)}"
    )


def _telegram_message(event: Event) -> str:
    status = EVENT_STATUS.get(event.kind, "info")
    return format_telegram_message(status, event.message, format_datetime(event.created_at))


# Telegram answers that stay the same: an incorrect token or chat.
TELEGRAM_PERMANENT = frozenset({400, 401, 403, 404})


def send_telegram(config: NotificationConfig, text: str) -> None:
    if config.telegram_error:
        raise DeliveryError(config.telegram_error)
    if not config.telegram_token or not config.telegram_chat_ids:
        raise ValueError("Type the Telegram token and the chat IDs")
    errors: list[str] = []
    permanent = True
    for chat_id in config.telegram_chat_ids:
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{config.telegram_token}/sendMessage",
                data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
                timeout=20,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            permanent = permanent and exc.response.status_code in TELEGRAM_PERMANENT
            errors.append(f"{chat_id}: HTTP {exc.response.status_code}")
        except Exception as exc:
            permanent = False
            message = str(exc).replace(config.telegram_token or "", "***")
            errors.append(f"{chat_id}: {type(exc).__name__}: {message}")
    if errors:
        raise DeliveryError("; ".join(errors), permanent=permanent)


def _subject(event: Event) -> str:
    labels = {
        "camera_offline": "Camera offline",
        "camera_recovery": "Camera recovered",
        "camera_stale": "Camera image does not change",
        "destination_offline": "Destination offline",
        "destination_recovery": "Destination recovered",
        "fallback_failed": "Placeholder not sent",
        "uploads_expired": "Images not sent",
        "disk_low": "Data disk almost full",
        "disk_recovery": "Data disk has free space",
        "tls_expiring": "TLS certificate expires soon",
        "tls_renewed": "TLS certificate renewed",
        "notification_failed": "Notification not sent",
        "error": "Webcam Manager error",
    }
    return f"[Webcam Manager] {labels.get(event.kind, event.kind)}"


def _body(event: Event) -> str:
    lines = [
        event.message,
        "",
        f"Time: {format_datetime(event.created_at)}",
        f"Event: {event.kind}",
    ]
    if event.camera_id:
        lines.append(f"Camera ID: {event.camera_id}")
    if event.destination_id:
        lines.append(f"Destination ID: {event.destination_id}")
    return "\n".join(lines)


@dataclass(slots=True)
class Delivery:
    """The result of one delivery to all recipients that did not get the message yet."""

    # Recipients that need no more attempts: sent, or refused with a permanent error.
    settled: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    retry: bool = False

    def fail(self, recipients: list[str], message: str, permanent: bool) -> None:
        self.errors.append(message)
        log.warning("notification failed: %s", message)
        if permanent:
            self.settled.update(recipients)
        else:
            self.retry = True


def _deliver_email(
    config: NotificationConfig, subject: str, body: str, done: Collection[str], result: Delivery
) -> None:
    keys = {f"email:{address}": address for address in config.smtp_to}
    open_keys = [key for key in keys if key not in done]
    if keys and not open_keys:
        return
    pending = replace(config, smtp_to=[keys[key] for key in open_keys])
    try:
        refused = _with_retries(lambda: send_email(pending, subject, body)) or {}
    except Exception as exc:
        result.fail(open_keys, f"email: {exc}", _is_permanent(exc))
        return
    for key in open_keys:
        answer = refused.get(keys[key])
        if answer is None:
            result.settled.add(key)
        else:
            code, text = answer
            detail = text.decode("utf-8", "replace") if isinstance(text, bytes) else text
            result.fail([key], f"email: {keys[key]}: {code} {detail}", 500 <= code < 600)


def _deliver_telegram(
    config: NotificationConfig, text: str, done: Collection[str], result: Delivery
) -> None:
    for chat_id in config.telegram_chat_ids or [""]:
        key = f"telegram:{chat_id}"
        if key in done:
            continue
        single = replace(config, telegram_chat_ids=[chat_id] if chat_id else [])
        try:
            _with_retries(lambda single=single: send_telegram(single, text))
        except Exception as exc:
            result.fail([key], f"telegram: {exc}", _is_permanent(exc))
        else:
            result.settled.add(key)


def deliver(
    config: NotificationConfig,
    subject: str,
    body: str,
    telegram_text: str,
    done: Collection[str] = (),
) -> Delivery:
    """Send to each recipient that is not in `done`."""
    result = Delivery()
    if config.smtp_enabled:
        _deliver_email(config, subject, body, done, result)
    if config.telegram_enabled:
        _deliver_telegram(config, telegram_text, done, result)
    return result


MAX_NOTIFY_ATTEMPTS = 5
RETRY_MIN_AGE = timedelta(minutes=2)
RETRY_MAX_AGE = timedelta(hours=24)

_in_flight: set[int] = set()
_dispatch_tasks: set[asyncio.Task] = set()


def _prepare(event_id: int) -> tuple[NotificationConfig, str, str, str, list[str]] | None:
    """Load the data for one delivery. Return None if there is nothing to send."""
    with SessionLocal() as db:
        event = db.get(Event, event_id)
        if event is None or event.notified:
            return None
        toggle = TOGGLES.get(event.kind)
        muted = False
        if event.camera_id:
            camera = db.get(Camera, event.camera_id)
            muted = bool(camera and camera.muted)
        if toggle is None or not appsettings.get_bool(db, toggle, True) or muted:
            event.notified = True
            db.commit()
            return None
        config = load_config(db, _settings())
        if not config.smtp_enabled and not config.telegram_enabled:
            event.notified = True
            db.commit()
            return None
        event.notify_attempts = (event.notify_attempts or 0) + 1
        subject = _subject(event)
        body = _body(event)
        telegram_text = _telegram_message(event)
        done = json.loads(event.notify_done or "[]")
        db.commit()
    return config, subject, body, telegram_text, done


def _record_delivery(event_id: int, result: Delivery) -> None:
    with SessionLocal() as db:
        event = db.get(Event, event_id)
        if event is None:
            return
        event.notified = not result.retry
        # The retry sends only to the recipients that did not get the message.
        done = set(json.loads(event.notify_done or "[]")) | result.settled
        event.notify_done = json.dumps(sorted(done)) if result.retry else None
        # Report a delivery problem one time for each event. Later retries do not report it
        # again.
        if result.errors and (event.notify_attempts or 0) <= 1:
            db.add(
                Event(
                    kind="notification_failed",
                    camera_id=event.camera_id,
                    destination_id=event.destination_id,
                    message="; ".join(result.errors),
                    notified=True,
                )
            )
        db.commit()


async def notify_event(event_id: int) -> bool:
    if event_id in _in_flight:
        return True
    _in_flight.add(event_id)
    try:
        prepared = await asyncio.to_thread(_prepare, event_id)
        if prepared is None:
            return True
        result = await asyncio.to_thread(deliver, *prepared)
        await asyncio.to_thread(_record_delivery, event_id, result)
        return not result.errors
    finally:
        _in_flight.discard(event_id)


async def _notify_many(event_ids: list[int]) -> None:
    for event_id in event_ids:
        try:
            await notify_event(event_id)
        except Exception:
            log.exception("notification for event %s failed", event_id)


def dispatch(event_ids: list[int]) -> None:
    """Send notifications in the background. Captures and uploads do not wait for them.

    Without an event loop (synchronous callers, tests), this function does nothing. The periodic
    retry job sends the events later.
    """
    if not event_ids:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_notify_many(list(event_ids)))
    _dispatch_tasks.add(task)
    task.add_done_callback(_dispatch_tasks.discard)


def _pending_event_ids() -> list[int]:
    now = utcnow()
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(Event.id)
                .where(
                    Event.notified.is_(False),
                    Event.notify_attempts < MAX_NOTIFY_ATTEMPTS,
                    Event.created_at < now - RETRY_MIN_AGE,
                    Event.created_at > now - RETRY_MAX_AGE,
                )
                .order_by(Event.created_at)
                .limit(50)
            ).all()
        )


async def retry_pending_notifications() -> None:
    """Send the events again that the server could not send before (for example, because the mail
    server was not available).
    """
    event_ids = await asyncio.to_thread(_pending_event_ids)
    await _notify_many(event_ids)


async def stop_dispatch(timeout: float = 5.0) -> None:
    tasks = list(_dispatch_tasks)
    if not tasks:
        return
    _done, pending = await asyncio.wait(tasks, timeout=timeout)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _settings() -> Settings:
    from .config import get_settings

    return get_settings()


async def send_test_email() -> None:
    # Test the server also when the notifications are off. Email destinations also use it.
    with SessionLocal() as db:
        config = load_config(db, _settings())
    refused = await asyncio.to_thread(
        _with_retries,
        lambda: send_email(
            config,
            "[Webcam Manager] Test email",
            f"This is a test message sent at {format_datetime(utcnow())}.",
        ),
    )
    if refused:
        raise DeliveryError("the server refused: " + ", ".join(refused))


async def send_test_telegram() -> None:
    # Test the bot also when the notifications are off. Telegram destinations also use it.
    with SessionLocal() as db:
        config = load_config(db, _settings())
    text = format_telegram_message("info", "Test message", format_datetime(utcnow()))
    await asyncio.to_thread(_with_retries, lambda: send_telegram(config, text))
