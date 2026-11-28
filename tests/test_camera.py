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


async def test_fetch_connection_error_is_redacted():
    transport = httpx.MockTransport(
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("boom"))
    )
    result = await fetch_snapshot(runtime(), FakeSettings(), transport=transport)
    assert not result.ok
    assert "ConnectError" in result.error
