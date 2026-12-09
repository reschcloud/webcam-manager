"""Check GitHub for a newer release and remember the result for the GUI footer.

The check only reads the public releases API. It sends no data about the installation
except the usual HTTP headers. Set ``WCM_UPDATE_CHECK=false`` to switch it off.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import httpx

from . import __version__
from .config import get_settings

log = logging.getLogger(__name__)

REPOSITORY = "reschcloud/webcam-manager"
REPOSITORY_URL = f"https://github.com/{REPOSITORY}"
RELEASES_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Release:
    version: str
    url: str


_latest: Release | None = None


def parse_version(value: str) -> tuple[int, int, int] | None:
    match = _VERSION.fullmatch(value.strip())
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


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


def update_available(current: str = __version__) -> Release | None:
    """The newest release if it is newer than the running version."""
    latest = _latest
    if latest is None:
        return None
    latest_parsed = parse_version(latest.version)
    current_parsed = parse_version(current)
    if latest_parsed is None or current_parsed is None or latest_parsed <= current_parsed:
        return None
    return latest


def remember(release: Release | None) -> None:
    global _latest
    _latest = release


async def check_for_update() -> None:
    if not get_settings().update_check:
        return
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(
                RELEASES_API,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"webcam-manager/{__version__}",
                },
            )
        response.raise_for_status()
        release = release_from_payload(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        log.info("update check failed: %s", type(exc).__name__)
        return
    if release is not None:
        remember(release)
        if update_available():
            log.info("a newer release is available: %s", release.version)
