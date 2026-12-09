# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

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

from .. import __version__, eventtext, i18n, updatecheck
from ..config import get_settings
from ..i18n import N_, t
from ..util import human_bytes
from .icons import destination_icon, mdi

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _duration(value: int | None) -> str:
    if value is None:
        return "—"
    if value < 1000:
        return f"{value} ms"
    return f"{i18n.number(value / 1000, 1)} s"


def _display_datetime(value) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    local = value.astimezone(get_settings().zone)
    return f"{i18n.datetime_short(local, seconds=True)} {local.strftime('%Z')}"


def _local(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(get_settings().zone)


def _short_datetime(value) -> str:
    """Short time: '22:15' today, '3 Dec 22:15' / '3. Dez. 22:15' this year, else the date."""
    if value is None:
        return "—"
    local = _local(value)
    now = _local(datetime.now(UTC))
    if local.date() == now.date():
        return local.strftime("%H:%M")
    if local.year == now.year:
        return f"{i18n.day_month(local)} {local.strftime('%H:%M')}"
    return i18n.datetime_short(local)


def _ago(value) -> str:
    if value is None:
        return t("never")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    seconds = (datetime.now(UTC) - value).total_seconds()
    if seconds < 60:
        return t("just now")
    if seconds < 3600:
        return t("{n} min ago", n=int(seconds // 60))
    if seconds < 86400:
        return t("{n} h ago", n=int(seconds // 3600))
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
        return t("1 day") if days == 1 else t("{n} days", n=days)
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
        label = t("Email") if protocol == "email" else "Telegram"
        target = destination.recipients or t("notification recipients")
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
    return ", ".join(
        f"{i18n.day_month(run.astimezone(zone), weekday=True)} {run.astimezone(zone):%H:%M}"
        for run in runs
    )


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
templates.env.globals["update_notice"] = updatecheck.notice
templates.env.globals["update_command"] = updatecheck.UPDATE_COMMAND
templates.env.globals["t"] = t
templates.env.globals["languages"] = i18n.LANGUAGES
templates.env.globals["js_messages"] = i18n.js_messages
templates.env.filters["number"] = i18n.number
templates.env.globals["repository_url"] = updatecheck.REPOSITORY_URL


def camera_state(camera) -> dict[str, str]:
    if not camera.enabled:
        return {"label": t("disabled"), "tone": "muted", "flash": ""}
    if camera.is_offline:
        return {"label": t("offline"), "tone": "error", "flash": "error"}
    if camera.recovering:
        return {"label": t("recovering"), "tone": "warn", "flash": "warn"}
    if camera.is_stale:
        return {"label": t("frozen"), "tone": "warn", "flash": "warn"}
    if camera.last_success_at:
        return {"label": t("online"), "tone": "ok", "flash": "ok"}
    return {"label": t("pending"), "tone": "muted", "flash": ""}


def destination_state(destination) -> dict[str, str]:
    if not destination.enabled:
        return {"label": t("disabled"), "tone": "muted", "flash": ""}
    if destination.is_offline:
        return {"label": t("offline"), "tone": "error", "flash": "error"}
    if destination.last_success_at:
        return {"label": t("online"), "tone": "ok", "flash": "ok"}
    return {"label": t("pending"), "tone": "muted", "flash": ""}


EVENT_LABELS = {
    "camera_offline": (N_("Camera offline"), "error"),
    "camera_recovery": (N_("Camera recovered"), "ok"),
    "camera_stale": (N_("Image unchanged"), "warn"),
    "destination_offline": (N_("Destination offline"), "error"),
    "destination_recovery": (N_("Destination recovered"), "ok"),
    "fallback_failed": (N_("Placeholder not sent"), "error"),
    "uploads_expired": (N_("Images not sent"), "error"),
    "notification_failed": (N_("Notification failed"), "warn"),
    "disk_low": (N_("Disk almost full"), "error"),
    "disk_recovery": (N_("Disk has free space"), "ok"),
    "tls_expiring": (N_("Certificate expires soon"), "warn"),
    "tls_renewed": (N_("Certificate renewed"), "ok"),
    "error": (N_("Error"), "error"),
}


def event_label(kind: str) -> str:
    label = EVENT_LABELS.get(kind)
    return t(label[0]) if label else kind.replace("_", " ").capitalize()


def event_tone(kind: str) -> str:
    return EVENT_LABELS.get(kind, ("", "muted"))[1]


TRANSFER_STATUS = {
    "pending": N_("Pending"),
    "in_progress": N_("Sending"),
    "ok": N_("Sent"),
    "failed": N_("Failed"),
    "expired": N_("Expired"),
    "superseded": N_("Replaced"),
}


def transfer_status(status: str) -> str:
    label = TRANSFER_STATUS.get(status)
    return t(label) if label else status.replace("_", " ").capitalize()


templates.env.filters["transfer_status"] = transfer_status
templates.env.filters["event_label"] = event_label
templates.env.filters["event_tone"] = event_tone
templates.env.filters["event_message"] = eventtext.display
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
    context.setdefault("lang", i18n.current())
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status_code
    )


class FieldError(ValueError):
    """A validation error for one form field. The GUI marks the field."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


FIELD_LABELS = {
    "interval_minutes": N_("capture interval (minutes)"),
    "interval_seconds": N_("capture interval (seconds)"),
    "offset_seconds": N_("offset (seconds)"),
    "random_offset_seconds": N_("random delay (seconds)"),
    "timeout_seconds": N_("request timeout (seconds)"),
    "failure_threshold": N_("offline threshold"),
    "recovery_threshold": N_("online threshold"),
    "stale_threshold": N_("unchanged-image threshold"),
    "port": N_("port"),
    "max_batch_size": N_("batch size"),
    "max_attempts": N_("attempts per file"),
    "max_age_hours": N_("give up after (hours)"),
    "upload_interval_minutes": N_("every (minutes)"),
    "upload_schedule": N_("schedule"),
}


def field_label(key: str) -> str:
    """Label of a form key. Example: 'Parameter set 2: random delay (seconds)'."""
    match = re.fullmatch(r"variant_(\d+)_(.+)", key)
    if match:
        return t("Parameter set {n}: {field}", n=match.group(1), field=field_label(match.group(2)))
    label = t(FIELD_LABELS[key]) if key in FIELD_LABELS else key.replace("_", " ")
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
        raise FieldError(t("{field} must be an integer.", field=field_label(key)), key) from exc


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
        raise FieldError(t("{field} must be a number.", field=field_label(key)), key) from exc
    if not math.isfinite(minutes):
        raise FieldError(t("{field} must be a number.", field=field_label(key)), key)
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
