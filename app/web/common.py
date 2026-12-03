from __future__ import annotations

import math
import secrets
from datetime import UTC
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..config import get_settings
from ..util import human_bytes

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _duration(value: int | None) -> str:
    if value is None:
        return "—"
    if value < 1000:
        return f"{value} ms"
    return f"{value / 1000:.1f} s"


def _display_datetime(value) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(get_settings().zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def _minutes(seconds: int | None) -> str:
    if seconds is None:
        return "0"
    value = round(seconds / 60, 2)
    return f"{value:g}"


templates.env.filters["dt"] = _display_datetime
templates.env.filters["bytes"] = human_bytes
templates.env.filters["duration"] = _duration
templates.env.filters["minutes"] = _minutes
templates.env.globals["app_version"] = __version__


def camera_state(camera) -> dict[str, str]:
    if not camera.enabled:
        return {"label": "disabled", "tone": "muted", "flash": ""}
    if camera.is_offline:
        return {"label": "offline", "tone": "error", "flash": "error"}
    if camera.recovering:
        return {"label": "recovering", "tone": "warn", "flash": "warn"}
    if camera.is_stale:
        return {"label": "stale", "tone": "warn", "flash": "warn"}
    if camera.last_success_at:
        return {"label": "online", "tone": "ok", "flash": "ok"}
    return {"label": "pending", "tone": "muted", "flash": ""}


def destination_state(destination) -> dict[str, str]:
    if not destination.enabled:
        return {"label": "disabled", "tone": "muted", "flash": ""}
    if destination.is_offline:
        return {"label": "offline", "tone": "error", "flash": "error"}
    if destination.last_success_at:
        return {"label": "online", "tone": "ok", "flash": "ok"}
    return {"label": "pending", "tone": "muted", "flash": ""}


templates.env.globals["camera_state"] = camera_state
templates.env.globals["destination_state"] = destination_state


def root_path(request: Request) -> str:
    return request.scope.get("root_path", "") or ""


def request_path(request: Request) -> str:
    path = request.url.path
    root = root_path(request)
    if root and path.startswith(root):
        path = path[len(root) :] or "/"
    return path


def redirect_to(request: Request, path: str, status_code: int = 303) -> RedirectResponse:
    if not path.startswith("/"):
        path = "/" + path
    return RedirectResponse(f"{root_path(request)}{path}", status_code=status_code)


def ensure_csrf(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return str(token)


def verify_csrf(request: Request, form) -> None:
    expected = request.session.get("csrf")
    provided = form.get("_csrf")
    if not expected or not provided or not secrets.compare_digest(str(provided), str(expected)):
        raise HTTPException(status_code=403, detail="CSRF validation failed")


def flash(request: Request, message: str, category: str = "ok") -> None:
    request.session.setdefault("_flashes", []).append({"message": message, "category": category})


def render(request: Request, name: str, *, status_code: int = 200, **context) -> HTMLResponse:
    flashes = request.session.pop("_flashes", [])
    context.setdefault("csrf", ensure_csrf(request))
    context.setdefault("user", request.session.get("user"))
    context.setdefault("flashes", flashes)
    context.setdefault("path", request_path(request))
    context.setdefault("root", root_path(request))
    context.setdefault("tz", get_settings().tz)
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status_code
    )


def form_text(form, key: str, default: str = "") -> str:
    value = form.get(key)
    if value is None:
        return default
    return str(value).strip()


def form_int(form, key: str, default: int) -> int:
    value = form.get(key)
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"{key.replace('_', ' ')} must be a number") from exc


def form_minutes(form, key: str, default_seconds: int, fallback_key: str | None = None) -> int:
    """Read a minutes field (decimal allowed) and return whole seconds."""
    value = form.get(key)
    if value is None or str(value).strip() == "":
        if fallback_key:
            return form_int(form, fallback_key, default_seconds)
        return default_seconds
    raw = str(value).strip().replace(",", ".")
    try:
        minutes = float(raw)
    except ValueError as exc:
        raise ValueError(f"{key.replace('_', ' ')} must be a number") from exc
    if not math.isfinite(minutes):
        raise ValueError(f"{key.replace('_', ' ')} must be a number")
    return int(round(minutes * 60))


def form_bool(form, key: str) -> bool:
    return str(form.get(key, "")).lower() in {"1", "true", "yes", "on"}


def form_list(form, key: str) -> list[str]:
    return [str(value) for value in form.getlist(key)]


def safe_next(value: str | None) -> str:
    if not value:
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
        return "/"
    if parts.path.startswith("//"):
        return "/"
    query = f"?{parts.query}" if parts.query else ""
    return parts.path + query
