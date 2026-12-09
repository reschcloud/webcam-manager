# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import httpx
import pytest

from app import updatecheck


@pytest.fixture(autouse=True)
def reset_latest(monkeypatch):
    monkeypatch.setattr(updatecheck, "_latest", None)


def test_parse_version():
    assert updatecheck.parse_version("v1.2.3") == (1, 2, 3)
    assert updatecheck.parse_version("0.10.0") == (0, 10, 0)
    assert updatecheck.parse_version("v1.2") is None
    assert updatecheck.parse_version("v1.2.3-rc1") is None


def test_release_from_payload_links_only_to_repository():
    release = updatecheck.release_from_payload(
        {"tag_name": "v1.4.0", "html_url": "https://evil.example/"}
    )
    assert release == updatecheck.Release(
        "1.4.0", "https://github.com/reschcloud/webcam-manager/releases/tag/v1.4.0"
    )
    assert updatecheck.release_from_payload({"tag_name": "nightly"}) is None
    assert updatecheck.release_from_payload([]) is None


def test_update_available_compares_versions_numerically():
    updatecheck.remember(updatecheck.Release("0.10.0", "u"))
    assert updatecheck.update_available("0.9.9") is not None
    assert updatecheck.update_available("0.10.0") is None
    assert updatecheck.update_available("1.0.0") is None


async def test_check_for_update_fetches_latest_release(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "update_check", True)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == updatecheck.RELEASES_API
        return httpx.Response(200, json={"tag_name": "v99.1.0"})

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    def client(**kwargs):
        return original(transport=transport, **kwargs)

    monkeypatch.setattr(updatecheck.httpx, "AsyncClient", client)
    await updatecheck.check_for_update()
    release = updatecheck.update_available()
    assert release is not None and release.version == "99.1.0"


async def test_check_for_update_ignores_errors_and_can_be_disabled(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "update_check", True)
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    original = httpx.AsyncClient
    monkeypatch.setattr(
        updatecheck.httpx, "AsyncClient", lambda **kw: original(transport=transport, **kw)
    )
    await updatecheck.check_for_update()
    assert updatecheck.update_available() is None

    monkeypatch.setattr(get_settings(), "update_check", False)
    await updatecheck.check_for_update()
    assert updatecheck.update_available() is None


@pytest.fixture()
def github(monkeypatch):
    """Answer the GitHub API locally and count the requests."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "update_check", True)
    monkeypatch.setattr(updatecheck, "__version__", "1.0.0")
    monkeypatch.setattr(updatecheck, "_checked_at", None)
    monkeypatch.setattr(updatecheck, "_ui_enabled", True)
    monkeypatch.setattr(updatecheck, "_dismissed", "")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"tag_name": "v1.1.0"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        updatecheck.httpx,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    return requests


async def test_check_runs_at_most_once_a_day_unless_forced(github):
    assert await updatecheck.check_for_update() == "available"
    assert await updatecheck.check_for_update() == "recent"
    assert len(github) == 1
    assert await updatecheck.check_for_update(force=True) == "available"
    assert len(github) == 2


async def test_check_sends_only_the_user_agent(github):
    await updatecheck.check_for_update()
    request = github[0]
    assert request.headers["user-agent"] == "webcam-manager/1.0.0"
    assert request.url.query == b""
    assert "cookie" not in request.headers and "authorization" not in request.headers


async def test_development_build_never_checks(github, monkeypatch):
    monkeypatch.setattr(updatecheck, "__version__", "dev")
    assert not updatecheck.is_release_build("dev")
    assert updatecheck.is_release_build("1.2.3")
    assert await updatecheck.check_for_update(force=True) == "disabled"
    assert github == []


async def test_settings_switch_stops_timer_but_not_check_now(github, monkeypatch):
    monkeypatch.setattr(updatecheck, "_ui_enabled", False)
    assert await updatecheck.check_for_update() == "disabled"
    assert await updatecheck.check_for_update(force=True) == "available"


async def test_environment_switch_wins_over_check_now(github, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "update_check", False)
    assert await updatecheck.check_for_update(force=True) == "disabled"
    assert github == []


def test_dismiss_hides_only_that_version(db, monkeypatch):
    monkeypatch.setattr(updatecheck, "_dismissed", "")
    updatecheck.remember(updatecheck.Release("1.1.0", "u"))
    notice = updatecheck.notice("1.0.0")
    assert notice is not None and not notice.dismissed
    assert notice.command == "./setup.sh update"

    updatecheck.dismiss(db, "1.1.0")
    notice = updatecheck.notice("1.0.0")
    assert notice is not None and notice.dismissed

    updatecheck.remember(updatecheck.Release("1.2.0", "u"))
    notice = updatecheck.notice("1.0.0")
    assert notice is not None and not notice.dismissed

    updatecheck.dismiss(db, "not-a-version")
    assert updatecheck.load_preferences(db) is None
    assert updatecheck._dismissed == "1.1.0"
