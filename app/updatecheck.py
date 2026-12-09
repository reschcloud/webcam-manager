# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Check GitHub for a newer release and remember the result for the GUI (ADR 0030, ADR 0033).

Follows the reschcloud project standard, section 4:

- asks ``releases/latest`` of the repository at most once every 24 hours (the scheduler
  calls ``check_for_update`` every hour; the call returns at once while the last answer is
  younger than a day), plus "Check now" in Settings;
- sends nothing except the usual HTTP headers and ``User-Agent: webcam-manager/<version>``;
- stays silent when offline and keeps the last result;
- is off with ``WCM_UPDATE_CHECK=false`` or the switch in Settings;
- never runs in a development build (version not ``X.Y.Z``).

The admin can hide the hint for one version; it comes back for the next one.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from sqlalchemy.orm import Session

from . import __version__, appsettings
from .config import get_settings

log = logging.getLogger(__name__)

REPOSITORY = "reschcloud/webcam-manager"
REPOSITORY_URL = f"https://github.com/{REPOSITORY}"
RELEASES_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
UPDATE_COMMAND = "./setup.sh update"
INTERVAL = timedelta(hours=24)
TIMEOUT_SECONDS = 5
SETTING_ENABLED = "update_check"
SETTING_DISMISSED = "update_dismissed"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")

CheckResult = Literal["disabled", "recent", "failed", "current", "available"]


@dataclass(frozen=True)
class Release:
    version: str
    url: str


@dataclass(frozen=True)
class Notice:
    """What the footer shows: the newer release and whether its hint is hidden."""

    version: str
    url: str
    command: str
    dismissed: bool


_latest: Release | None = None
_checked_at: datetime | None = None
_ui_enabled = True
_dismissed = ""


def parse_version(value: str) -> tuple[int, int, int] | None:
    match = _VERSION.fullmatch(value.strip())
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def is_release_build(version: str | None = None) -> bool:
    return parse_version(__version__ if version is None else version) is not None


def release_from_payload(payload: object) -> Release | None:
    """The release in a GitHub API answer, or None if the answer is not usable."""
    if not isinstance(payload, dict):
        return None
    tag = payload.get("tag_name")
    if not isinstance(tag, str):
        return None
    parsed = parse_version(tag)
    if parsed is None:
        return None
    version = "{}.{}.{}".format(*parsed)
    # Link only to this repository. Do not trust a URL from the answer.
    return Release(version=version, url=f"{REPOSITORY_URL}/releases/tag/v{version}")


def update_available(current: str | None = None) -> Release | None:
    """The newest release if it is newer than the running version."""
    current = __version__ if current is None else current
    latest = _latest
    if latest is None:
        return None
    latest_parsed = parse_version(latest.version)
    current_parsed = parse_version(current)
    if latest_parsed is None or current_parsed is None or latest_parsed <= current_parsed:
        return None
    return latest


def notice(current: str | None = None) -> Notice | None:
    release = update_available(current)
    if release is None:
        return None
    return Notice(
        version=release.version,
        url=release.url,
        command=UPDATE_COMMAND,
        dismissed=release.version == _dismissed,
    )


def remember(release: Release | None) -> None:
    global _latest
    _latest = release


def checked_at() -> datetime | None:
    return _checked_at


def env_enabled() -> bool:
    """False when WCM_UPDATE_CHECK=false: then the switch in Settings cannot turn it on."""
    return get_settings().update_check


def ui_enabled() -> bool:
    return _ui_enabled


def load_preferences(db: Session) -> None:
    global _ui_enabled, _dismissed
    _ui_enabled = appsettings.get_bool(db, SETTING_ENABLED, True)
    _dismissed = appsettings.get_setting(db, SETTING_DISMISSED) or ""


def save_enabled(db: Session, enabled: bool) -> None:
    global _ui_enabled
    appsettings.set_setting(db, SETTING_ENABLED, "true" if enabled else "false")
    db.commit()
    _ui_enabled = enabled


def dismiss(db: Session, version: str) -> None:
    global _dismissed
    if parse_version(version) is None:
        return
    appsettings.set_setting(db, SETTING_DISMISSED, version)
    db.commit()
    _dismissed = version


async def check_for_update(*, force: bool = False) -> CheckResult:
    """Ask GitHub for the latest release. ``force`` is "Check now": ignore the 24 h limit
    and the switch in Settings, but never WCM_UPDATE_CHECK=false or a development build."""
    global _checked_at
    if not env_enabled() or not is_release_build():
        return "disabled"
    now = datetime.now(UTC)
    if not force:
        if not _ui_enabled:
            return "disabled"
        if _checked_at is not None and now - _checked_at < INTERVAL:
            return "recent"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = await client.get(
                RELEASES_API,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"webcam-manager/{__version__}",
                },
            )
        response.raise_for_status()
        release = release_from_payload(response.json())
    except (TimeoutError, httpx.HTTPError, ValueError) as exc:
        log.info("update check failed: %s", type(exc).__name__)
        return "failed"
    _checked_at = now
    if release is not None:
        remember(release)
    if update_available():
        log.info("a newer release is available: %s", _latest.version if _latest else "?")
        return "available"
    return "current"
