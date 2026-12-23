# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from app.camera import CameraRuntime, auth_kwargs, fetch_snapshot
from app.imaging import make_placeholder


class FakeSettings:
    secret_key = "test-secret-key"
    secret_key_previous = None
    max_download_bytes = 5_000_000


def runtime(**overrides) -> CameraRuntime:
    values = dict(
        id=1,
        name="cam",
        url="http://camera.local/snap.jpg",
        auth_type="none",
        username=None,
        password_enc=None,
        token_enc=None,
        auth_param_name=None,
        extra_headers={},
        verify_tls=True,
        timeout_seconds=5,
    )
    values.update(overrides)
    return CameraRuntime(**values)


def test_user_agent_tracks_package_version():
    from app import __version__
    from app.camera import USER_AGENT

    assert USER_AGENT == f"webcam-manager/{__version__}"


def test_basic_auth_uses_httpx_auth():
    from app.crypto import encrypt_with_keys

    kwargs = auth_kwargs(
        runtime(
            auth_type="basic",
            username="u",
            password_enc=encrypt_with_keys("test-secret-key", "pw"),
        ),
        FakeSettings(),
    )
    assert isinstance(kwargs["auth"], httpx.BasicAuth)
    request = next(kwargs["auth"].auth_flow(httpx.Request("GET", "http://x")))
    assert request.headers["Authorization"].startswith("Basic ")


def test_digest_auth_uses_httpx_auth():
    from app.crypto import encrypt_with_keys

    kwargs = auth_kwargs(
        runtime(
            auth_type="digest",
            username="u",
            password_enc=encrypt_with_keys("test-secret-key", "pw"),
        ),
        FakeSettings(),
    )
    assert isinstance(kwargs["auth"], httpx.DigestAuth)


def test_bearer_and_custom_header():
    from app.crypto import encrypt_with_keys

    token = encrypt_with_keys("test-secret-key", "abc")
    bearer = auth_kwargs(runtime(auth_type="bearer", token_enc=token), FakeSettings())
    assert bearer["headers"]["Authorization"] == "Bearer abc"
    header = auth_kwargs(
        runtime(auth_type="header", token_enc=token, auth_param_name="X-Api-Key"),
        FakeSettings(),
    )
    assert header["headers"]["X-Api-Key"] == "abc"


def test_query_token():
    from app.crypto import encrypt_with_keys

    token = encrypt_with_keys("test-secret-key", "abc")
    kwargs = auth_kwargs(
        runtime(auth_type="query", token_enc=token, auth_param_name="token"),
        FakeSettings(),
    )
    assert kwargs["params"] == {"token": "abc"}


def test_invalid_auth_configuration():
    with pytest.raises(ValueError):
        auth_kwargs(runtime(auth_type="header"), FakeSettings())
    with pytest.raises(ValueError):
        auth_kwargs(runtime(auth_type="unknown"), FakeSettings())


async def test_fetch_success_and_auth_header():
    jpeg = make_placeholder("cam", datetime(2026, 1, 1))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Test"] == "yes"
        return httpx.Response(200, content=jpeg, headers={"content-type": "image/jpeg"})

    result = await fetch_snapshot(
        runtime(extra_headers={"X-Test": "yes"}),
        FakeSettings(),
        transport=httpx.MockTransport(handler),
    )
    assert result.ok
    assert result.data == jpeg
    assert result.status_code == 200


async def test_fetch_http_error():
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="nope"))
    result = await fetch_snapshot(runtime(), FakeSettings(), transport=transport)
    assert not result.ok
    assert "HTTP 404" in result.error


async def test_fetch_empty_body():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b""))
    result = await fetch_snapshot(runtime(), FakeSettings(), transport=transport)
    assert not result.ok
    assert "empty" in result.error


async def test_fetch_size_limit():
    settings = FakeSettings()
    settings.max_download_bytes = 10
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 20))
    result = await fetch_snapshot(runtime(), settings, transport=transport)
    assert not result.ok
    assert "exceeds" in result.error


async def test_same_origin_redirect_is_followed():
    jpeg = make_placeholder("cam", datetime(2026, 1, 1))
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(200, content=jpeg, headers={"content-type": "image/jpeg"})

    result = await fetch_snapshot(
        runtime(url="http://camera.local/start"),
        FakeSettings(),
        transport=httpx.MockTransport(handler),
    )
    assert result.ok
    assert calls == ["http://camera.local/start", "http://camera.local/final"]


async def test_cross_origin_redirect_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://other.local/snap.jpg"})

    result = await fetch_snapshot(runtime(), FakeSettings(), transport=httpx.MockTransport(handler))
    assert not result.ok
    assert "cross-origin" in result.error


async def test_https_to_http_redirect_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://camera.local/final"})

    result = await fetch_snapshot(
        runtime(url="https://camera.local/start"),
        FakeSettings(),
        transport=httpx.MockTransport(handler),
    )
    assert not result.ok
    assert "HTTPS-to-HTTP" in result.error


async def test_fetch_connection_error_is_redacted():
    transport = httpx.MockTransport(
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("boom"))
    )
    result = await fetch_snapshot(runtime(), FakeSettings(), transport=transport)
    assert not result.ok
    assert "could not connect" in result.error


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://cam.test/snap?channel=1&res=2", b"/snap?channel=1&res=2&key=a%26b"),
        ("http://cam.test/snap?key=old&channel=1", b"/snap?channel=1&key=a%26b"),
        ("http://cam.test/snap?live", b"/snap?live&key=a%26b"),
        ("http://cam.test/snap", b"/snap?key=a%26b"),
    ],
)
async def test_query_token_keeps_the_query_of_the_camera_path(url, expected):
    from app.crypto import encrypt_with_keys

    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path)
        return httpx.Response(200, content=make_placeholder("cam", datetime(2026, 1, 1)))

    result = await fetch_snapshot(
        runtime(
            url=url,
            auth_type="query",
            auth_param_name="key",
            token_enc=encrypt_with_keys("test-secret-key", "a&b"),
        ),
        FakeSettings(),
        transport=httpx.MockTransport(handler),
    )
    assert result.ok, result.error
    assert seen == [expected]


@pytest.mark.parametrize("token", ["FAKE-TOKEN ", "FAKE-TOKEN\u00fc"])
async def test_invalid_header_value_does_not_show_the_token(token):
    from app.crypto import encrypt_with_keys

    # Port 9 on the loopback address: the request fails before or at the connection.
    result = await fetch_snapshot(
        runtime(
            url="http://127.0.0.1:9/snap",
            auth_type="bearer",
            token_enc=encrypt_with_keys("test-secret-key", token),
        ),
        FakeSettings(),
    )
    assert not result.ok
    assert "FAKE-TOKEN" not in (result.error or "")


def test_protocol_error_text_hides_the_header_value():
    from app.camera import describe_fetch_error

    error = httpx.LocalProtocolError("Illegal header value b'Bearer FAKE-TOKEN '")
    assert "FAKE-TOKEN" not in describe_fetch_error(error)
