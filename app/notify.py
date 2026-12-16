# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import html
import logging
import smtplib
import ssl
import time
from dataclasses import dataclass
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


def split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [
        part.strip()
        for part in value.replace(";", ",").replace("\n", ",").split(",")
        if part.strip()
    ]


def load_config(db: Session, settings: Settings) -> NotificationConfig:
    try:
        smtp_password = decrypt(settings, appsettings.get_setting(db, "smtp_password_enc"))
    except ValueError:
        log.exception("cannot decrypt SMTP password")
        smtp_password = None
    try:
        telegram_token = decrypt(settings, appsettings.get_setting(db, "telegram_bot_token_enc"))
    except ValueError:
        log.exception("cannot decrypt Telegram token")
        telegram_token = None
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
    )


def _with_retries(func, attempts: int = 3):
    last_error: Exception | None = None
    for index in range(attempts):
        try:
            return func()
        except Exception as exc:
            last_error = exc
            if index < attempts - 1:
                time.sleep(2**index)
    raise last_error  # type: ignore[misc]


def open_smtp(config: NotificationConfig, timeout: int = 20) -> smtplib.SMTP:
    """SMTP session after connection and sign-in (for notifications and email destinations)."""
    if not config.smtp_host:
        raise ValueError("SMTP host is required")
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


def send_email(config: NotificationConfig, subject: str, body: str) -> None:
    if not config.smtp_host or not config.smtp_to:
        raise ValueError("SMTP host and recipients are required")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = smtp_sender(config)
    message["To"] = ", ".join(config.smtp_to)
    message.set_content(body)

    with open_smtp(config) as server:
        server.send_message(message)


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


def send_telegram(config: NotificationConfig, text: str) -> None:
    if not config.telegram_token or not config.telegram_chat_ids:
        raise ValueError("Type the Telegram token and the chat IDs")
    errors: list[str] = []
    for chat_id in config.telegram_chat_ids:
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{config.telegram_token}/sendMessage",
                data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
                timeout=20,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            errors.append(f"{chat_id}: HTTP {exc.response.status_code}")
        except Exception as exc:
            message = str(exc).replace(config.telegram_token or "", "***")
            errors.append(f"{chat_id}: {type(exc).__name__}: {message}")
    if errors:
        raise RuntimeError("; ".join(errors))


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


def deliver(config: NotificationConfig, subject: str, body: str, telegram_text: str) -> list[str]:
    errors: list[str] = []
    if config.smtp_enabled:
        try:
            _with_retries(lambda: send_email(config, subject, body))
        except Exception as exc:
            errors.append(f"email: {exc}")
            log.warning("email notification failed: %s", exc)
    if config.telegram_enabled:
        try:
            _with_retries(lambda: send_telegram(config, telegram_text))
        except Exception as exc:
            errors.append(f"telegram: {exc}")
            log.warning("telegram notification failed: %s", exc)
    return errors


MAX_NOTIFY_ATTEMPTS = 5
RETRY_MIN_AGE = timedelta(minutes=2)
RETRY_MAX_AGE = timedelta(hours=24)

_in_flight: set[int] = set()
_dispatch_tasks: set[asyncio.Task] = set()


def _mark_notified(event_id: int) -> None:
    with SessionLocal() as db:
        event = db.get(Event, event_id)
        if event is not None and not event.notified:
            event.notified = True
            db.commit()


def _prepare(event_id: int) -> tuple[NotificationConfig, str, str, str] | None:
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
        db.commit()
    return config, subject, body, telegram_text


def _record_delivery(event_id: int, errors: list[str]) -> None:
    with SessionLocal() as db:
        event = db.get(Event, event_id)
        if event is None:
            return
        event.notified = not errors
        # Report a delivery problem one time for each event. Later retries do not report it
        # again.
        if errors and (event.notify_attempts or 0) <= 1:
            db.add(
                Event(
                    kind="notification_failed",
                    camera_id=event.camera_id,
                    destination_id=event.destination_id,
                    message="; ".join(errors),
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
        config, subject, body, telegram_text = prepared
        errors = await asyncio.to_thread(deliver, config, subject, body, telegram_text)
        await asyncio.to_thread(_record_delivery, event_id, errors)
        return not errors
    finally:
        _in_flight.discard(event_id)


async def _notify_many(event_ids: list[int]) -> None:
    for event_id in event_ids:
        try:
            await notify_event(event_id)
        except Exception:
            log.exception("notification for event %s failed", event_id)


def dispatch(event_ids: list[int], *, muted: bool = False) -> None:
    """Send notifications in the background. Captures and uploads do not wait for them.

    Without an event loop (synchronous callers, tests), this function does nothing. The periodic
    retry job sends the events later.
    """
    if not event_ids:
        return
    if muted:
        for event_id in event_ids:
            _mark_notified(event_id)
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
    await asyncio.to_thread(
        _with_retries,
        lambda: send_email(
            config,
            "[Webcam Manager] Test email",
            f"This is a test message sent at {format_datetime(utcnow())}.",
        ),
    )


async def send_test_telegram() -> None:
    # Test the bot also when the notifications are off. Telegram destinations also use it.
    with SessionLocal() as db:
        config = load_config(db, _settings())
    text = format_telegram_message("info", "Test message", format_datetime(utcnow()))
    await asyncio.to_thread(_with_retries, lambda: send_telegram(config, text))
