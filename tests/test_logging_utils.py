# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging

from app.logging_utils import SensitiveDataFilter, redact_log_text


def test_redact_telegram_token_and_query_values():
    text = (
        "HTTP Request: GET https://api.telegram.org/bot123456:ABCdef/sendMessage"
        "?chat_id=42&text=hello"
    )
    redacted = redact_log_text(text)
    assert "ABCdef" not in redacted
    assert "chat_id=42" not in redacted
    assert "bot***" in redacted


def test_redact_userinfo_and_camera_query_token():
    text = "https://user:secret@camera.local/snap.jpg?token=abc&x=1"
    redacted = redact_log_text(text)
    assert "secret" not in redacted
    assert "token=abc" not in redacted
    assert "user:secret" not in redacted


def test_filter_rewrites_log_record():
    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        "GET https://api.telegram.org/bot1:secret/sendMessage?chat_id=1",
        (),
        None,
    )
    assert SensitiveDataFilter().filter(record) is True
    message = record.getMessage()
    assert "secret" not in message
    assert "chat_id=1" not in message
