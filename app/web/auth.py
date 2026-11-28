from __future__ import annotations

import asyncio
import hmac
import time
from collections import deque
from ipaddress import ip_address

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
_lock = asyncio.Lock()
LIMIT = 5
WINDOW_SECONDS = 60


def client_ip(request: Request) -> str:
    settings = get_settings()
    peer = request.client.host if request.client else "unknown"
    try:
        peer_address = ip_address(peer)
    except ValueError:
        return peer
    for network in settings.trusted_networks:
        if peer_address in network:
            forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            if forwarded:
                return forwarded
            break
    return peer


async def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    async with _lock:
        entries = _attempts.setdefault(ip, deque())
        while entries and entries[0] < now - WINDOW_SECONDS:
            entries.popleft()
        if len(entries) >= LIMIT:
            return True
        entries.append(now)
        return False


def _check_credentials(username: str, password: str) -> bool:
    settings = get_settings()
    user_ok = hmac.compare_digest(username, settings.admin_user)
    if settings.admin_password_hash:
        password_ok = verify_password(password, settings.admin_password_hash)
    else:
        password_ok = hmac.compare_digest(password, settings.admin_password)
    return user_ok and password_ok


@router.get("/login", response_class=HTMLResponse, name="login")
async def login_page(request: Request):
    if request.session.get("user"):
        return redirect_to(request, "/")
    return render(
        request,
        "login.html",
        next=safe_next(request.query_params.get("next")),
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
    if not _check_credentials(username, password):
        return render(
            request,
            "login.html",
            error="Invalid username or password.",
            next=safe_next(form_text(form, "next")),
            status_code=400,
        )
    request.session.clear()
    request.session["user"] = username
    request.session["csrf"] = ""
    flash(request, "Signed in.")
    return redirect_to(request, safe_next(form_text(form, "next")))


@router.post("/logout", name="logout")
async def logout(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    request.session.clear()
    return redirect_to(request, "/login")
