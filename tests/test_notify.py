# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import smtplib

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
    monkeypatch.setattr(notify, "send_email", lambda config, subject, body: sent.append("email"))
    monkeypatch.setattr(
        notify, "send_telegram", lambda config, subject, body: sent.append("telegram")
    )

    await notify.send_test_email()
    await notify.send_test_telegram()

    assert sent == ["email", "telegram"]
