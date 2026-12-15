# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import hmac
import time
from collections import deque
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from ..config import Settings, get_settings
from ..crypto import derive_key, password_fingerprint, verify_password
from ..i18n import t
from .common import (
    flash,
    form_text,
    redirect_to,
    render,
    safe_next,
    verify_csrf,
)

router = APIRouter()

_attempts: dict[str, deque[float]] = {}
_global_attempts: deque[float] = deque()
_lock = asyncio.Lock()
LIMIT = 5
GLOBAL_LIMIT = 60
WINDOW_SECONDS = 60
MAX_TRACKED = 4096


def resolve_client_ip(
    peer: str,
    forwarded_header: str,
    networks: list,
) -> str:
    """Select the rightmost address in a proxy chain that we do not trust.

    The leftmost value can come from the client. Start at the trusted end to ignore false entries.
    """
    try:
        peer_address = ip_address(peer)
    except ValueError:
        return peer
    if not any(peer_address in network for network in networks):
        return peer

    candidates = [part.strip() for part in forwarded_header.split(",") if part.strip()]
    candidates.append(peer)
    for raw in reversed(candidates):
        try:
            address = ip_address(raw)
        except ValueError:
            continue
        if any(address in network for network in networks):
            continue
        return str(address)
    return peer


def client_ip(request: Request) -> str:
    settings = get_settings()
    peer = request.client.host if request.client else "unknown"
    return resolve_client_ip(
        peer, request.headers.get("x-forwarded-for", ""), settings.trusted_networks
    )


def rate_limit_key(ip: str) -> str:
    """Group IPv6 clients by /64. Usually, one host controls a full prefix."""
    try:
        address = ip_address(ip)
    except ValueError:
        return ip
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ip_network(f"{address}/64", strict=False))
    return str(address)


async def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - WINDOW_SECONDS
    key = rate_limit_key(ip)
    async with _lock:
        while _global_attempts and _global_attempts[0] < cutoff:
            _global_attempts.popleft()
        if len(_attempts) > MAX_TRACKED:
            # Forget only the clients whose time window is over. Never remove an active counter.
            # This would reset the limit of an attacker.
            for stale in [k for k, v in _attempts.items() if not v or v[-1] < cutoff]:
                _attempts.pop(stale, None)
        entries = _attempts.setdefault(key, deque())
        while entries and entries[0] < cutoff:
            entries.popleft()
        # The global limit stops guesses from many addresses.
        if len(entries) >= LIMIT or len(_global_attempts) >= GLOBAL_LIMIT:
            return True
        entries.append(now)
        _global_attempts.append(now)
        return False


REMEMBER_COOKIE = "wcm_remember"


def _remember_serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        derive_key(settings.secret_key, "remember-login").hex(),
        salt="webcam-manager-remember",
    )


def set_remember_cookie(response: Response, settings: Settings) -> None:
    """Keep the sign-in alive after the normal session expires (ADR 0039)."""
    token = _remember_serializer(settings).dumps(
        {
            "user": settings.admin_user,
            "pw": password_fingerprint(settings),
            "sv": settings.session_version,
        }
    )
    response.set_cookie(
        REMEMBER_COOKIE,
        token,
        max_age=settings.remember_max_age,
        path="/",
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )


def clear_remember_cookie(response: Response) -> None:
    response.delete_cookie(REMEMBER_COOKIE, path="/")


def restore_remember(request: Request) -> bool:
    """Rebuild the session from a valid "Stay signed in" cookie."""
    settings = get_settings()
    raw = request.cookies.get(REMEMBER_COOKIE)
    if not raw:
        return False
    try:
        data, issued = _remember_serializer(settings).loads(
            raw,
            max_age=settings.remember_max_age,
            return_timestamp=True,
        )
    except BadSignature:
        return False
    if not isinstance(data, dict):
        return False
    fingerprint = password_fingerprint(settings)
    if (
        data.get("user") != settings.admin_user
        or data.get("pw") != fingerprint
        or data.get("sv") != settings.session_version
    ):
        return False
    issued_at = issued.timestamp()
    age = time.time() - issued_at
    if age < 0 or age > settings.remember_max_age:
        return False
    request.session.clear()
    request.session["user"] = settings.admin_user
    request.session["sv"] = settings.session_version
    request.session["pw"] = fingerprint
    request.session["iat"] = int(issued_at)
    request.session["csrf"] = ""
    request.session["remember"] = True
    return True


def _check_password(password: str) -> bool:
    settings = get_settings()
    if settings.using_legacy_password_hash:
        return verify_password(password, settings.admin_password_hash or "")
    # compare_digest() refuses non-ASCII str. Compare UTF-8 bytes.
    return hmac.compare_digest(password.encode("utf-8"), settings.admin_password.encode("utf-8"))


def _check_username(username: str) -> bool:
    settings = get_settings()
    return hmac.compare_digest(username.encode("utf-8"), settings.admin_user.encode("utf-8"))


@router.get("/login", response_class=HTMLResponse, name="login")
async def login_page(request: Request):
    if request.session.get("user"):
        return redirect_to(request, "/")
    next_value = safe_next(request.query_params.get("next"))
    return render(
        request,
        "login.html",
        next=next_value,
        expired=request.query_params.get("expired") == "1",
        remember=False,
        admin_user=get_settings().admin_user,
    )


@router.post("/login", response_class=HTMLResponse, name="login_post")
async def login(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    ip = client_ip(request)
    remember = form_text(form, "remember") == "1"
    settings = get_settings()
    if await _rate_limited(ip):
        return render(
            request,
            "login.html",
            error=t("Too many sign-in attempts. Wait one minute, then try again."),
            next=safe_next(form_text(form, "next")),
            remember=remember,
            admin_user=settings.admin_user,
            status_code=429,
        )
    username = form_text(form, "username")
    password = str(form.get("password", ""))
    username_ok = _check_username(username)
    # scrypt is slow by design. Do not run it on the event loop.
    password_ok = await asyncio.to_thread(_check_password, password)
    if not (username_ok and password_ok):
        return render(
            request,
            "login.html",
            error=t("The user name or password is not correct."),
            next=safe_next(form_text(form, "next")),
            remember=remember,
            admin_user=settings.admin_user,
            status_code=400,
        )
    request.session.clear()
    request.session["user"] = settings.admin_user
    request.session["sv"] = settings.session_version
    request.session["pw"] = password_fingerprint(settings)
    request.session["iat"] = int(time.time())
    request.session["csrf"] = ""
    request.session["remember"] = remember
    flash(request, t("You are signed in."))
    response = redirect_to(request, safe_next(form_text(form, "next")))
    if remember:
        set_remember_cookie(response, settings)
    else:
        clear_remember_cookie(response)
    return response


@router.post("/logout", name="logout")
async def logout(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    request.session.clear()
    # The dashboard is public. Show it after sign-out.
    response = redirect_to(request, "/")
    clear_remember_cookie(response)
    return response
