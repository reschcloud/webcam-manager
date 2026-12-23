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
from app.util import utcnow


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


def _enable(db, *, email: str = "", chats: str = "") -> Event:
    from app.config import get_settings

    if email:
        appsettings.set_setting(db, "smtp_enabled", "true")
        appsettings.set_setting(db, "smtp_host", "mail.example.test")
        appsettings.set_setting(db, "smtp_to", email)
    if chats:
        appsettings.set_setting(db, "telegram_enabled", "true")
        appsettings.set_setting(db, "telegram_bot_token_enc", encrypt(get_settings(), "123:secret"))
        appsettings.set_setting(db, "telegram_chat_ids", chats)
    event = Event(kind="camera_offline", message="down", created_at=utcnow())
    db.add(event)
    db.commit()
    return event


async def test_retry_sends_only_to_the_recipients_that_failed(db, monkeypatch):
    event = _enable(db, email="ops@example.test", chats="1,2,3")
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    emails: list[list[str]] = []
    monkeypatch.setattr(notify, "send_email", lambda config, *args: emails.append(config.smtp_to))
    status = {"1": 200, "2": 503, "3": 403}
    posted: list[str] = []

    def post(url, data=None, timeout=None):
        posted.append(data["chat_id"])
        return httpx.Response(status[data["chat_id"]], request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    assert await notify.notify_event(event.id) is False
    # Chat 2 gets three attempts. Chat 3 refused the bot: one attempt.
    assert posted == ["1", "2", "2", "2", "3"]
    db.expire_all()
    assert db.get(Event, event.id).notified is False

    posted.clear()
    status["2"] = 200
    assert await notify.notify_event(event.id) is True
    assert posted == ["2"]
    assert emails == [["ops@example.test"]]
    db.expire_all()
    stored = db.get(Event, event.id)
    assert stored.notified is True and stored.notify_done is None


async def test_permanent_error_is_reported_and_not_retried(db, monkeypatch):
    event = _enable(db, chats="42")
    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, **kwargs: httpx.Response(401, request=httpx.Request("POST", url)),
    )
    assert await notify.notify_event(event.id) is False
    db.expire_all()
    assert db.get(Event, event.id).notified is True
    assert db.query(Event).filter(Event.kind == "notification_failed").count() == 1


def test_refused_email_recipient_does_not_repeat_the_message(monkeypatch):
    config = _config("starttls")
    config.smtp_to = ["a@example.test", "b@example.test", "c@example.test"]
    refused = {"b@example.test": (450, b"later"), "c@example.test": (550, b"unknown")}
    monkeypatch.setattr(notify, "send_email", lambda *args: refused)
    result = notify.deliver(config, "s", "b", "t")
    assert result.settled == {"email:a@example.test", "email:c@example.test"}
    assert result.retry is True
    assert len(result.errors) == 2


def test_unreadable_secrets_are_an_error(db, monkeypatch):
    from app.config import get_settings

    _enable(db, email="ops@example.test", chats="42")
    appsettings.set_setting(db, "smtp_user", "user")
    appsettings.set_setting(db, "smtp_password_enc", "broken")
    appsettings.set_setting(db, "telegram_bot_token_enc", "broken")
    db.commit()
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(smtplib, "SMTP", lambda *args, **kwargs: pytest.fail("connected"))
    result = notify.deliver(notify.load_config(db, get_settings()), "s", "b", "t")
    assert result.retry is True
    assert all("cannot decrypt" in error for error in result.errors) and len(result.errors) == 2
