from __future__ import annotations

import asyncio
import hmac
import time
from collections import deque
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..config import get_settings
from ..crypto import verify_password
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
    """Pick the rightmost untrusted address from a proxy chain.

    Taking the leftmost value trusts a client-supplied X-Forwarded-For prefix;
    walking from the trusted end ignores spoofed entries.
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
    """Group IPv6 clients by /64: one host usually controls a whole prefix."""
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
            # Only forget clients whose window has passed; never evict an
            # active counter (that would reset an attacker's own limit).
            for stale in [k for k, v in _attempts.items() if not v or v[-1] < cutoff]:
                _attempts.pop(stale, None)
        entries = _attempts.setdefault(key, deque())
        while entries and entries[0] < cutoff:
            entries.popleft()
        # The global cap bounds distributed guessing from many addresses.
        if len(entries) >= LIMIT or len(_global_attempts) >= GLOBAL_LIMIT:
            return True
        entries.append(now)
        _global_attempts.append(now)
        return False


def _check_credentials(username: str, password: str) -> bool:
    settings = get_settings()
    # compare_digest() rejects non-ASCII str; compare UTF-8 bytes instead.
    user_ok = hmac.compare_digest(username.encode("utf-8"), settings.admin_user.encode("utf-8"))
    if settings.admin_password_hash:
        password_ok = verify_password(password, settings.admin_password_hash)
    else:
        password_ok = hmac.compare_digest(
            password.encode("utf-8"), settings.admin_password.encode("utf-8")
        )
    return user_ok and password_ok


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
    )


@router.post("/login", response_class=HTMLResponse, name="login_post")
async def login(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    ip = client_ip(request)
    if await _rate_limited(ip):
        return render(
            request,
            "login.html",
            error="Too many login attempts. Try again in a minute.",
            next=safe_next(form_text(form, "next")),
            status_code=429,
        )
    username = form_text(form, "username")
    password = str(form.get("password", ""))
    # scrypt is deliberately slow; keep it off the event loop.
    if not await asyncio.to_thread(_check_credentials, username, password):
        return render(
            request,
            "login.html",
            error="Invalid username or password.",
            next=safe_next(form_text(form, "next")),
            status_code=400,
        )
    request.session.clear()
    request.session["user"] = username
    request.session["sv"] = get_settings().session_version
    request.session["iat"] = int(time.time())
    request.session["csrf"] = ""
    flash(request, "Signed in.")
    return redirect_to(request, safe_next(form_text(form, "next")))


@router.post("/logout", name="logout")
async def logout(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    request.session.clear()
    return redirect_to(request, "/login")
