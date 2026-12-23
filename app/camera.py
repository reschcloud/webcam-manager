# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote_plus, urljoin, urlsplit

import httpx

from . import __version__
from .config import Settings
from .crypto import decrypt
from .util import redact_text

USER_AGENT = f"webcam-manager/{__version__}"


@dataclass(frozen=True, slots=True)
class CameraRuntime:
    id: int
    name: str
    url: str
    auth_type: str
    username: str | None
    password_enc: str | None
    token_enc: str | None
    auth_param_name: str | None
    extra_headers: dict[str, str]
    verify_tls: bool
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class FetchResult:
    ok: bool
    data: bytes | None = None
    error: str | None = None
    status_code: int | None = None
    duration_ms: int = 0


def runtime_from_camera(camera, variant=None) -> CameraRuntime:
    return CameraRuntime(
        id=camera.id,
        name=camera.name,
        url=variant.url if variant is not None else camera.url,
        auth_type=camera.auth_type,
        username=camera.username,
        password_enc=camera.password_enc,
        token_enc=camera.token_enc,
        auth_param_name=camera.auth_param_name,
        extra_headers=dict(camera.extra_headers or {}),
        verify_tls=bool(camera.verify_tls),
        timeout_seconds=int(camera.timeout_seconds),
    )


def auth_kwargs(runtime: CameraRuntime, settings: Settings) -> dict[str, Any]:
    headers = {str(key): str(value) for key, value in (runtime.extra_headers or {}).items()}
    kwargs: dict[str, Any] = {}
    password = decrypt(settings, runtime.password_enc) or ""
    token = decrypt(settings, runtime.token_enc) or ""

    if runtime.auth_type == "none":
        pass
    elif runtime.auth_type == "basic":
        kwargs["auth"] = httpx.BasicAuth(runtime.username or "", password)
    elif runtime.auth_type == "digest":
        kwargs["auth"] = httpx.DigestAuth(runtime.username or "", password)
    elif runtime.auth_type == "bearer":
        headers["Authorization"] = f"Bearer {token}"
    elif runtime.auth_type == "header":
        if not runtime.auth_param_name:
            raise ValueError("header authentication requires a header name")
        headers[runtime.auth_param_name] = token
    elif runtime.auth_type == "query":
        if not runtime.auth_param_name:
            raise ValueError("query authentication requires a parameter name")
        kwargs["params"] = {runtime.auth_param_name: token}
    else:
        raise ValueError(f"unsupported camera auth type {runtime.auth_type!r}")

    if headers:
        kwargs["headers"] = headers
    return kwargs


def _with_params(url: str, params: dict[str, str] | None) -> str:
    """Add query parameters and keep the query of the URL.

    ``params=`` of httpx replaces the query of the URL: the channel or the resolution of the
    camera path would be lost.
    """
    if not params:
        return url
    parts = urlsplit(url)
    kept = [
        item
        for item in parts.query.split("&")
        if item and unquote_plus(item.split("=", 1)[0]) not in params
    ]
    added = [f"{quote(key, safe='')}={quote(value, safe='')}" for key, value in params.items()]
    return parts._replace(query="&".join(kept + added), fragment="").geturl()


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or (443 if scheme == "https" else 80)
    return scheme, (parts.hostname or "").lower(), port


async def fetch_snapshot(
    runtime: CameraRuntime,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchResult:
    """Get one image. The timeout applies to the full request, not to each read."""
    started = time.perf_counter()
    limit = max(1, runtime.timeout_seconds)
    try:
        async with asyncio.timeout(limit):
            return await _fetch(runtime, settings, transport, started)
    except TimeoutError:
        return FetchResult(
            False,
            error=f"the camera did not send an image in {limit} s",
            duration_ms=_elapsed(started),
        )


async def _fetch(
    runtime: CameraRuntime,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    started: float,
) -> FetchResult:
    try:
        kwargs = auth_kwargs(runtime, settings)
        params = kwargs.pop("params", None)
        timeout = httpx.Timeout(max(1, runtime.timeout_seconds))
        current_url = runtime.url
        async with httpx.AsyncClient(
            verify=bool(runtime.verify_tls),
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            for _ in range(6):
                async with client.stream(
                    "GET", _with_params(current_url, params), **kwargs
                ) as response:
                    status = response.status_code
                    if status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            return FetchResult(
                                False,
                                error=f"HTTP {status} redirect without Location",
                                status_code=status,
                                duration_ms=_elapsed(started),
                            )
                        target = urljoin(current_url, location)
                        target_parts = urlsplit(target)
                        if target_parts.scheme not in {"http", "https"}:
                            return FetchResult(
                                False,
                                error="redirect to a non-HTTP URL refused",
                                status_code=status,
                                duration_ms=_elapsed(started),
                            )
                        if (
                            urlsplit(runtime.url).scheme.lower() == "https"
                            and target_parts.scheme.lower() == "http"
                        ):
                            return FetchResult(
                                False,
                                error="HTTPS-to-HTTP redirect refused",
                                status_code=status,
                                duration_ms=_elapsed(started),
                            )
                        if _origin(target) != _origin(runtime.url):
                            return FetchResult(
                                False,
                                error="cross-origin redirect refused to protect credentials",
                                status_code=status,
                                duration_ms=_elapsed(started),
                            )
                        current_url = target
                        continue

                    if status >= 400:
                        return FetchResult(
                            False,
                            error=f"HTTP {status} {response.reason_phrase}".strip(),
                            status_code=status,
                            duration_ms=_elapsed(started),
                        )
                    declared = response.headers.get("content-length")
                    if (
                        declared
                        and declared.isdigit()
                        and int(declared) > settings.max_download_bytes
                    ):
                        return FetchResult(
                            False,
                            error=f"response exceeds {settings.max_download_bytes} bytes",
                            status_code=status,
                            duration_ms=_elapsed(started),
                        )
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > settings.max_download_bytes:
                            return FetchResult(
                                False,
                                error=f"response exceeds {settings.max_download_bytes} bytes",
                                status_code=status,
                                duration_ms=_elapsed(started),
                            )
                        chunks.append(chunk)

                data = b"".join(chunks)
                if not data:
                    return FetchResult(
                        False,
                        error="empty response body",
                        status_code=status,
                        duration_ms=_elapsed(started),
                    )
                return FetchResult(
                    True, data=data, status_code=status, duration_ms=_elapsed(started)
                )
        return FetchResult(
            False,
            error="too many redirects",
            duration_ms=_elapsed(started),
        )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        return FetchResult(
            False,
            error=redact_text(describe_fetch_error(exc)),
            duration_ms=_elapsed(started),
        )


def describe_fetch_error(exc: Exception) -> str:
    """Error text for the GUI and for notifications."""
    if isinstance(exc, (httpx.LocalProtocolError, UnicodeError)):
        # The original text contains the header value, which can be the token.
        return "invalid character in the token, the user name or a request header"
    detail = str(exc).strip()
    if isinstance(exc, httpx.ConnectTimeout):
        message = "connection timed out (camera unreachable?)"
    elif isinstance(exc, httpx.TimeoutException):
        message = "camera stopped responding before the image was complete"
    elif isinstance(exc, httpx.ConnectError):
        message = "could not connect to the camera"
    elif isinstance(exc, httpx.RemoteProtocolError):
        message = "camera sent an invalid HTTP response"
    elif isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        message = "invalid camera URL"
    elif isinstance(exc, ValueError):
        return detail or "invalid camera settings"
    else:
        message = "request failed"
    return f"{message}: {detail}" if detail else message


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
