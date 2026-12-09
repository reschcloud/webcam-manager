# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Setting

DEFAULTS: dict[str, str] = {
    "smtp_enabled": "false",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password_enc": "",
    "smtp_from": "",
    "smtp_to": "",
    "smtp_mode": "starttls",
    "telegram_enabled": "false",
    "telegram_bot_token_enc": "",
    "telegram_chat_ids": "",
    "notify_camera_offline": "true",
    "notify_camera_recovery": "true",
    "notify_camera_stale": "true",
    "notify_destination_offline": "true",
    "notify_destination_recovery": "true",
    "notify_fallback_failed": "true",
    "notify_uploads_expired": "true",
    "notify_disk_low": "true",
    "notify_tls_expiring": "true",
    "snapshot_retention_days": "30",
    "event_retention_days": "90",
    "stats_retention_days": "400",
    "cache_quota_mb": "0",
    "update_check": "true",
    "update_dismissed": "",
}


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    row = db.get(Setting, key)
    if row is not None:
        return row.value
    if default is not None:
        return default
    return DEFAULTS.get(key)


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def get_bool(db: Session, key: str, default: bool = False) -> bool:
    value = get_setting(db, key)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_int(db: Session, key: str, default: int) -> int:
    value = get_setting(db, key)
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def seed_defaults(db: Session) -> None:
    existing = set(db.scalars(select(Setting.key)).all())
    changed = False
    for key, value in DEFAULTS.items():
        if key not in existing:
            db.add(Setting(key=key, value=value))
            changed = True
    if changed:
        db.commit()
