from __future__ import annotations

import asyncio
import math
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .. import __version__, updatecheck
from ..config import get_settings
from ..util import human_bytes
from .icons import destination_icon, mdi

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


def _local(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(get_settings().zone)


def _short_datetime(value) -> str:
    """Short time: '22:15' today, '3 Dec 22:15' this year, else the full date."""
    if value is None:
        return "—"
    local = _local(value)
    now = _local(datetime.now(UTC))
    if local.date() == now.date():
        return local.strftime("%H:%M")
    if local.year == now.year:
        return f"{local.day} {local.strftime('%b %H:%M')}"
    return local.strftime("%Y-%m-%d %H:%M")


def _ago(value) -> str:
    if value is None:
        return "never"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    seconds = (datetime.now(UTC) - value).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return _short_datetime(value)


def _host(url: str | None) -> str:
    """Host[:port] of a URL. Never the user information, path or query."""
    if not url:
        return ""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port else host


def _every(seconds: int | None) -> str:
    """Interval as text: '10 s', '1 min', '1 min 30 s', '2 h', '1 day'."""
    seconds = int(seconds or 0)
    if seconds < 60:
        return f"{seconds} s"
    if seconds % 86400 == 0:
        days = seconds // 86400
        return f"{days} day" if days == 1 else f"{days} days"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min" + (f" {rest} s" if rest else "")


def _minutes(seconds: int | None) -> str:
    if seconds is None:
        return "0"
    value = round(seconds / 60, 2)
    return f"{value:g}"


def _web_url(url: str | None) -> str:
    """The web page of the camera (scheme://host[:port]/). Never the user information, path or
    query.

    The image path or query can contain tokens. Thus, the link contains only the origin.
    """
    if not url:
        return ""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"  # IPv6 literal
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "") + "/"


def _destination_summary(destination) -> str:
    protocol = destination.protocol
    if protocol in ("email", "telegram"):
        label = "Email" if protocol == "email" else "Telegram"
        target = destination.recipients or "notification recipients"
        return f"{label} · {target}"
    mode = f" {destination.ftps_mode}" if protocol == "ftps" else ""
    return f"{protocol.upper()}{mode} · {destination.host}"


async def placeholder_response(camera_name: str, camera_fallback: str | None) -> Response:
    """The placeholder that a camera sends now (for previews in the GUI)."""
    from ..imaging import make_placeholder
    from ..storage import fallback_source
    from ..timeslots import localize
    from ..util import utcnow

    settings = get_settings()

    def build() -> bytes:
        slot = localize(utcnow(), settings.zone)
        source = fallback_source(settings, camera_fallback)
        try:
            return make_placeholder(camera_name, slot, source)
        except ValueError:
            return make_placeholder(camera_name, slot, None)

    data = await asyncio.to_thread(build)
    return Response(data, media_type="image/jpeg")


def _cron_next(expression: str | None, count: int = 3) -> str:
    """The next run times of a schedule in local time. Example: "Fri 4 Dec 12:00"."""
    from datetime import UTC, datetime

    from ..config import get_settings
    from ..timeslots import next_cron_runs

    if not expression:
        return ""
    zone = get_settings().zone
    try:
        runs = next_cron_runs(expression, zone, datetime.now(UTC), count)
    except ValueError:
        return ""
    return ", ".join(run.astimezone(zone).strftime("%a %-d %b %H:%M") for run in runs)


templates.env.filters["dt"] = _display_datetime
templates.env.filters["bytes"] = human_bytes
templates.env.filters["duration"] = _duration
templates.env.filters["minutes"] = _minutes
templates.env.filters["dt_short"] = _short_datetime
templates.env.filters["ago"] = _ago
templates.env.filters["host"] = _host
templates.env.filters["web_url"] = _web_url
templates.env.filters["destination_summary"] = _destination_summary
templates.env.filters["cron_next"] = _cron_next
templates.env.filters["every"] = _every
templates.env.globals["app_version"] = __version__
templates.env.globals["mdi"] = mdi
templates.env.globals["destination_icon"] = destination_icon
templates.env.globals["update_available"] = updatecheck.update_available
templates.env.globals["repository_url"] = updatecheck.REPOSITORY_URL


def camera_state(camera) -> dict[str, str]:
    if not camera.enabled:
        return {"label": "disabled", "tone": "muted", "flash": ""}
    if camera.is_offline:
        return {"label": "offline", "tone": "error", "flash": "error"}
    if camera.recovering:
        return {"label": "recovering", "tone": "warn", "flash": "warn"}
    if camera.is_stale:
        return {"label": "frozen", "tone": "warn", "flash": "warn"}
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


EVENT_LABELS = {
    "camera_offline": ("Camera offline", "error"),
    "camera_recovery": ("Camera recovered", "ok"),
    "camera_stale": ("Image unchanged", "warn"),
    "destination_offline": ("Destination offline", "error"),
    "destination_recovery": ("Destination recovered", "ok"),
    "fallback_failed": ("Placeholder not sent", "error"),
    "uploads_expired": ("Images not sent", "error"),
    "notification_failed": ("Notification failed", "warn"),
    "disk_low": ("Disk almost full", "error"),
    "disk_recovery": ("Disk has free space", "ok"),
    "tls_expiring": ("Certificate expires soon", "warn"),
    "tls_renewed": ("Certificate renewed", "ok"),
    "error": ("Error", "error"),
}


def event_label(kind: str) -> str:
    return EVENT_LABELS.get(kind, (kind.replace("_", " ").capitalize(), "muted"))[0]


def event_tone(kind: str) -> str:
    return EVENT_LABELS.get(kind, ("", "muted"))[1]


templates.env.filters["event_label"] = event_label
templates.env.filters["event_tone"] = event_tone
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


class FieldError(ValueError):
    """A validation error for one form field. The GUI marks the field."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


FIELD_LABELS = {
    "interval_minutes": "capture interval (minutes)",
    "interval_seconds": "capture interval (seconds)",
    "offset_seconds": "offset (seconds)",
    "random_offset_seconds": "random delay (seconds)",
    "timeout_seconds": "request timeout (seconds)",
    "failure_threshold": "offline threshold",
    "recovery_threshold": "online threshold",
    "stale_threshold": "unchanged-image threshold",
    "port": "port",
    "max_batch_size": "batch size",
    "max_attempts": "attempts per file",
    "max_age_hours": "give up after (hours)",
    "upload_interval_minutes": "every (minutes)",
    "upload_schedule": "schedule",
}


def field_label(key: str) -> str:
    """Label of a form key. Example: 'Parameter set 2: random delay (seconds)'."""
    match = re.fullmatch(r"variant_(\d+)_(.+)", key)
    if match:
        return f"Parameter set {match.group(1)}: {field_label(match.group(2))}"
    label = FIELD_LABELS.get(key, key.replace("_", " "))
    return label[:1].upper() + label[1:]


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
        raise FieldError(f"{field_label(key)} must be an integer.", key) from exc


def form_minutes(form, key: str, default_seconds: int, fallback_key: str | None = None) -> int:
    """Read a minutes field (decimals are possible) and return full seconds."""
    value = form.get(key)
    if value is None or str(value).strip() == "":
        if fallback_key:
            return form_int(form, fallback_key, default_seconds)
        return default_seconds
    raw = str(value).strip().replace(",", ".")
    try:
        minutes = float(raw)
    except ValueError as exc:
        raise FieldError(f"{field_label(key)} must be a number.", key) from exc
    if not math.isfinite(minutes):
        raise FieldError(f"{field_label(key)} must be a number.", key)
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


def confirmation_page(
    request: Request,
    form,
    *,
    title: str,
    message: str,
    button: str,
    cancel: str,
    danger: bool = True,
) -> HTMLResponse | None:
    """Ask before an action that deletes data, if the form does not contain a confirmation.

    The JavaScript dialog sets ``confirmed=1``. Without JavaScript, the user gets this page. The
    server does not delete without a confirmation.
    """
    if form_bool(form, "confirmed"):
        return None
    return render(
        request,
        "confirm.html",
        title=title,
        message=message,
        button=button,
        action=request_path(request),
        cancel=cancel,
        danger=danger,
    )
