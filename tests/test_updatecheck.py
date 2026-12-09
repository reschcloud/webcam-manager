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
