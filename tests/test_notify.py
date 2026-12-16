# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import smtplib
from datetime import datetime

import httpx
import pytest

from app import appsettings, notify
from app.crypto import encrypt
from app.models import Event
from app.notify import NotificationConfig, send_email


def _config(mode: str) -> NotificationConfig:
    return NotificationConfig(
        smtp_enabled=True,
        smtp_host="mail.example.test",
        smtp_port=587,
        smtp_user="user",
        smtp_password="secret",
        smtp_from="webcam@example.test",
        smtp_to=["ops@example.test"],
        smtp_mode=mode,
        telegram_enabled=False,
        telegram_token=None,
        telegram_chat_ids=[],
    )


class FakeSMTP:
    instances = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.context = kwargs.get("context")
        self.logged_in = False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self, context=None):
        self.context = context

    def login(self, user, password):
        self.logged_in = True

    def send_message(self, message):
        self.message = message


class FakeSMTPSSL(FakeSMTP):
    pass


def test_starttls_uses_verified_context(monkeypatch):
    FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    send_email(_config("starttls"), "subject", "body")
    instance = FakeSMTP.instances[0]
    assert instance.context is not None
    assert instance.context.check_hostname is True
    assert instance.context.verify_mode.name == "CERT_REQUIRED"


def test_ssl_uses_verified_context(monkeypatch):
    FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    send_email(_config("ssl"), "subject", "body")
    instance = FakeSMTP.instances[0]
    assert instance.context is not None
    assert instance.context.verify_mode.name == "CERT_REQUIRED"


async def test_settings_tests_work_with_notifications_switched_off(db, monkeypatch):
    from app import appsettings, notify

    appsettings.set_setting(db, "smtp_enabled", "false")
    appsettings.set_setting(db, "telegram_enabled", "false")
    db.commit()
    sent: list[str] = []
    telegram_text: list[str] = []
    monkeypatch.setattr(notify, "send_email", lambda config, subject, body: sent.append("email"))
    monkeypatch.setattr(notify, "send_telegram", lambda config, text: telegram_text.append(text))

    await notify.send_test_email()
    await notify.send_test_telegram()

    assert sent == ["email"]
    assert telegram_text == [
        f"<b>Webcam Manager</b>\n\nℹ️ Test message\n\n{notify.format_datetime(notify.utcnow())}"
    ]


def _telegram_config() -> NotificationConfig:
    return NotificationConfig(
        smtp_enabled=False,
        smtp_host="",
        smtp_port=587,
        smtp_user="",
        smtp_password=None,
        smtp_from="",
        smtp_to=[],
        smtp_mode="starttls",
        telegram_enabled=True,
        telegram_token="123:secret",
        telegram_chat_ids=["42"],
    )


def test_telegram_notification_format(monkeypatch):
    posted: list[dict] = []

    def post(url, data=None, timeout=None):
        posted.append({"url": url, "data": data})
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    event = Event(
        kind="camera_offline",
        message="Camera 'Garden' <offline>",
        created_at=datetime(2026, 12, 16, 10, 30, 0),
    )
    text = notify._telegram_message(event)
    notify.send_telegram(_telegram_config(), text)

    assert posted[0]["data"]["parse_mode"] == "HTML"
    assert posted[0]["data"]["text"] == (
        "<b>Webcam Manager</b>\n\n❌ Camera 'Garden' &lt;offline&gt;\n\n2026-12-16 10:30:00 UTC"
    )


@pytest.mark.parametrize(
    ("kind", "emoji"),
    [
        ("camera_offline", "❌"),
        ("destination_offline", "❌"),
        ("fallback_failed", "❌"),
        ("uploads_expired", "❌"),
        ("disk_low", "❌"),
        ("error", "❌"),
        ("camera_stale", "⚠️"),
        ("notification_failed", "⚠️"),
        ("tls_expiring", "⚠️"),
        ("camera_recovery", "✅"),
        ("destination_recovery", "✅"),
        ("disk_recovery", "✅"),
        ("tls_renewed", "✅"),
    ],
)
def test_telegram_status_emoji(kind, emoji):
    event = Event(
        kind=kind,
        message="Meldung",
        created_at=datetime(2026, 12, 16, 10, 30, 0),
    )
    lines = notify._telegram_message(event).split("\n")
    assert lines[0] == "<b>Webcam Manager</b>"
    assert lines[1] == ""
    assert lines[2] == f"{emoji} Meldung"
    assert lines[3] == ""
    assert lines[4] == "2026-12-16 10:30:00 UTC"
    assert len(lines) == 5


async def test_event_notification_sends_telegram_format(db, monkeypatch):
    from app.config import get_settings

    appsettings.set_setting(db, "telegram_enabled", "true")
    appsettings.set_setting(db, "telegram_bot_token_enc", encrypt(get_settings(), "123:secret"))
    appsettings.set_setting(db, "telegram_chat_ids", "42")
    event = Event(
        kind="camera_recovery",
        message="Camera 'Garden' is online again",
        created_at=datetime(2026, 12, 16, 10, 30, 0),
    )
    db.add(event)
    db.commit()

    posted: list[dict] = []

    def post(url, data=None, timeout=None):
        posted.append({"url": url, "data": data})
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    assert await notify.notify_event(event.id)
    assert posted[0]["data"]["text"] == (
        "<b>Webcam Manager</b>\n\n✅ Camera 'Garden' is online again\n\n2026-12-16 10:30:00 UTC"
    )
