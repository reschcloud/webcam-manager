# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import hmac
import time
from collections import deque
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from .. import passkeys
from ..config import Settings, get_settings
from ..crypto import derive_key, password_fingerprint, verify_password
from ..db import get_db
from ..i18n import t
from .common import (
    flash,
    form_text,
    redirect_to,
    render,
    root_path,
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
        # A proxy can add its own header line instead of extending the line of the client.
        peer,
        ", ".join(request.headers.getlist("x-forwarded-for")),
        settings.trusted_networks,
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
# The single admin account has no configurable name (ADR 0045); this only marks a session.
ADMIN = "admin"


def _remember_serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        derive_key(settings.secret_key, "remember-login").hex(),
        salt="webcam-manager-remember",
    )


def set_remember_cookie(request: Request, response: Response, settings: Settings) -> None:
    """Keep the sign-in of this session alive after the normal session expires (ADR 0039)."""
    token = _remember_serializer(settings).dumps(
        {
            "pw": password_fingerprint(settings),
            "sv": settings.session_version,
            "iat": request.session["iat"],
            "passkey": request.session.get("passkey"),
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
    if data.get("pw") != fingerprint or data.get("sv") != settings.session_version:
        return False
    issued_at = issued.timestamp()
    if isinstance(data.get("iat"), int):
        # A cookie that was written again later keeps the time of the sign-in.
        issued_at = min(issued_at, data["iat"])
    age = time.time() - issued_at
    if age < 0 or age > settings.remember_max_age:
        return False
    _start_session(request, int(issued_at), True, data.get("passkey"))
    return True


def _start_session(request: Request, issued_at: int, remember: bool, passkey: str | None) -> None:
    """Sign in. ``passkey`` is the credential ID: the session ends when it is deleted."""
    settings = get_settings()
    request.session.clear()
    request.session["user"] = ADMIN
    request.session["sv"] = settings.session_version
    request.session["pw"] = password_fingerprint(settings)
    request.session["iat"] = issued_at
    request.session["csrf"] = ""
    request.session["remember"] = remember
    if passkey is not None:
        request.session["passkey"] = passkey


async def passkey_deleted(request: Request) -> bool:
    """True if a passkey started this session and does not exist any more."""
    passkey = request.session.get("passkey")
    return passkey is not None and not await asyncio.to_thread(passkeys.exists, passkey)


def _finish_sign_in(request: Request, response: Response, remember: bool) -> None:
    flash(request, t("You are signed in."))
    if remember:
        set_remember_cookie(request, response, get_settings())
    else:
        clear_remember_cookie(response)


def _check_password(password: str) -> bool:
    settings = get_settings()
    if settings.using_legacy_password_hash:
        return verify_password(password, settings.admin_password_hash or "")
    # compare_digest() refuses non-ASCII str. Compare UTF-8 bytes.
    return hmac.compare_digest(password.encode("utf-8"), settings.admin_password.encode("utf-8"))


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
    )


@router.post("/login", response_class=HTMLResponse, name="login_post")
async def login(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    ip = client_ip(request)
    remember = form_text(form, "remember") == "1"
    if await _rate_limited(ip):
        return render(
            request,
            "login.html",
            error=t("Too many sign-in attempts. Wait one minute, then try again."),
            next=safe_next(form_text(form, "next")),
            remember=remember,
            status_code=429,
        )
    password = str(form.get("password", ""))
    # scrypt is slow by design. Do not run it on the event loop.
    password_ok = await asyncio.to_thread(_check_password, password)
    if not password_ok:
        return render(
            request,
            "login.html",
            error=t("The password is not correct."),
            next=safe_next(form_text(form, "next")),
            remember=remember,
            status_code=400,
        )
    _start_session(request, int(time.time()), remember, None)
    response = redirect_to(request, safe_next(form_text(form, "next")))
    _finish_sign_in(request, response, remember)
    return response


# Passkeys (ADR 0046): app.js calls these routes with JSON and shows the "error" of a refusal.


async def limit_attempts(request: Request) -> None:
    """Count one attempt with a password or passkey. All of them share one limit."""
    if await _rate_limited(client_ip(request)):
        raise HTTPException(429, t("Too many sign-in attempts. Wait one minute, then try again."))


async def confirm_password(request: Request, password: object) -> None:
    """Ask for the password again before a change that gives lasting access."""
    await limit_attempts(request)
    if not await asyncio.to_thread(_check_password, str(password or "")):
        raise HTTPException(403, t("The password is not correct."))


def credential_of(payload: dict) -> dict:
    credential = payload.get("credential")
    if not isinstance(credential, dict):
        raise HTTPException(400, t("The answer of the passkey is not valid."))
    return credential


@router.get("/login/passkey", name="login_passkey_available")
async def login_passkey_available(host: str = "", db: Session = Depends(get_db)):
    return {"available": passkeys.available_for(db, host)}


@router.post("/login/passkey/options", name="login_passkey_options")
async def login_passkey_options(request: Request, payload: dict = Body()):
    verify_csrf(request, payload)
    return passkeys.login_options(request)


@router.post("/login/passkey", name="login_passkey")
async def login_passkey(request: Request, payload: dict = Body(), db: Session = Depends(get_db)):
    verify_csrf(request, payload)
    await limit_attempts(request)
    passkey = passkeys.authenticate(db, credential_of(payload))
    if passkey is None:
        raise HTTPException(401, t("This passkey is not valid here. Sign in with the password."))
    remember = payload.get("remember") is True
    _start_session(request, int(time.time()), remember, passkey.credential_id)
    target = root_path(request) + safe_next(str(payload.get("next") or "/"))
    response = JSONResponse({"next": target})
    _finish_sign_in(request, response, remember)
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
