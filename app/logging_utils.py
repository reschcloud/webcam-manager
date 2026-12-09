# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging
import re

from .util import redact_text

_TELEGRAM_TOKEN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_QUERY_VALUE = re.compile(r"(?<=[?&])([^=&\s]+)=([^&\s]+)")
_USERINFO = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")


def redact_log_text(value: str) -> str:
    value = _TELEGRAM_TOKEN.sub("bot***", value)
    value = _USERINFO.sub(r"\1***@", value)
    value = _QUERY_VALUE.sub(r"\1=***", value)
    return redact_text(value)


class SensitiveDataFilter(logging.Filter):
    """Hide URLs, query values and bot tokens in the log records of the HTTP libraries."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = redact_log_text(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # At INFO level, HTTPX logs the full request URLs. These contain query tokens and the
    # Telegram bot token in the path.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    root = logging.getLogger()
    filter_ = SensitiveDataFilter()
    for handler in root.handlers:
        if not any(isinstance(item, SensitiveDataFilter) for item in handler.filters):
            handler.addFilter(filter_)
