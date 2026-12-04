from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage, timeslots
from ..camera import CameraRuntime, fetch_snapshot
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..imaging import PreparedImage, prepare_image
from ..models import Camera, CameraDestination, CameraVariant, Destination, Snapshot
from ..scheduler import (
    image_limit,
    reschedule_camera,
    spawn_capture,
    unschedule_camera,
)
from ..stats import latest_snapshot
from ..transfers.messaging import MESSAGE_PROTOCOLS
from ..util import redact_text, utcnow
from .common import (
    FieldError,
    confirmation_page,
    flash,
    form_bool,
    form_int,
    form_minutes,
    form_text,
    placeholder_response,
    redirect_to,
    render,
    safe_next,
    verify_csrf,
)

router = APIRouter()
log = logging.getLogger(__name__)

AUTH_TYPES = {"none", "basic", "digest", "bearer", "query", "header"}
FALLBACK_MODES = {"off", "once", "every_slot"}
LOCAL_DEFAULT = "{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg"
# %z keeps names unique in the repeated hour when DST ends.
ARCHIVE_DEFAULT = "{variant_slug}_{timestamp:%Y%m%d-%H%M%S%z}.jpg"
LATEST_DEFAULT = "{variant_slug}.jpg"
MAX_VARIANTS = 3
VARIANT_NAMES = ("Default", "", "")
MAX_FALLBACK_BYTES = 10 * 1024 * 1024


def split_camera_url(url: str) -> tuple[str, str, str]:
    """Split a stored URL into the form's protocol, host and path/query parts."""
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return (parts.scheme or "http", host, path)


def safe_camera_url(url: str) -> str:
    """Strip URL userinfo before rendering it back into a form."""
    scheme, host, path = split_camera_url(url)
    if not host:
        return url
    return compose_camera_url(scheme, host, path)


def _url_origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    return (parts.scheme.lower(), (parts.hostname or "").lower(), port)


def compose_camera_url(scheme: str, host: str, path: str) -> str:
    scheme = scheme if scheme in {"http", "https"} else "http"
    host = host.strip()
    if not host:
        return ""
    path = path.strip()
    if not path:
        path = "/"
    elif path.startswith("?"):
        path = f"/{path}"
    elif not path.startswith("/"):
        path = f"/{path}"
    return f"{scheme}://{host}{path}"


def _parse_extra_headers(raw: str) -> dict[str, str]:
    try:
        headers = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"Extra headers must be valid JSON: {exc}") from exc
    if not isinstance(headers, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in headers.items()
    ):
        raise ValueError("Extra headers must be a JSON object with string values.")
    return headers


def _all_destinations(db: Session) -> list[Destination]:
    return list(db.scalars(select(Destination).order_by(Destination.name)).all())


def _default_links(destinations: list[Destination]) -> dict[int, dict]:
    return {
        destination.id: {
            "enabled": False,
            "remote_dir_template": "{camera_slug}",
            "archive_filename_template": ARCHIVE_DEFAULT,
            "latest_filename": "",
        }
        for destination in destinations
    }


def _variant_form(
    index: int,
    *,
    variant=None,
    url: str = "",
    interval_seconds: int = 300,
    offset_seconds: int = 0,
    random_offset_seconds: int = 0,
    active_from: str = "",
    active_until: str = "",
    local_filename_template: str = LOCAL_DEFAULT,
    enabled: bool | None = None,
) -> dict:
    raw_url = variant.url if variant is not None else url
    safe_url = safe_camera_url(raw_url) if raw_url else ""
    scheme, host, path = split_camera_url(safe_url) if safe_url else ("http", "", "/")
    if variant is not None:
        return {
            "slot": index,
            "id": variant.id,
            "name": variant.name,
            "url": safe_url,
            "url_display": safe_url,
            "url_scheme": scheme,
            "url_host": host,
            "url_path": path,
            "interval_seconds": variant.interval_seconds,
            "offset_seconds": variant.offset_seconds,
            "random_offset_seconds": variant.random_offset_seconds,
            "active_from": variant.active_from or "",
            "active_until": variant.active_until or "",
            "local_filename_template": variant.local_filename_template,
            "archive_filename_template": variant.archive_filename_template or "",
            "latest_filename": variant.latest_filename or "",
            "enabled": variant.enabled,
        }
    return {
        "slot": index,
        "id": None,
        "name": VARIANT_NAMES[index - 1],
        "url": safe_url,
        "url_display": safe_url,
        "url_scheme": scheme,
        "url_host": host,
        "url_path": path,
        "interval_seconds": interval_seconds,
        "offset_seconds": offset_seconds,
        "random_offset_seconds": random_offset_seconds,
        "active_from": active_from,
        "active_until": active_until,
        "local_filename_template": local_filename_template,
        "archive_filename_template": "",
        "latest_filename": "",
        "enabled": index == 1 if enabled is None else enabled,
    }


def _variant_from_request(
    form, index: int, existing: dict | None, base_scheme: str, base_host: str
) -> dict:
    prefix = f"variant_{index}_"
    raw_url = form_text(form, prefix + "url")
    if prefix + "path" in form:
        path = form_text(form, prefix + "path", "/")
        url = compose_camera_url(base_scheme, base_host, path)
    elif raw_url:
        url = raw_url
    elif base_host:
        url = compose_camera_url(base_scheme, base_host, "/")
    else:
        url = ""
    safe_url = safe_camera_url(url) if url else ""
    scheme, host, parsed_path = (
        split_camera_url(safe_url)
        if safe_url
        else (
            base_scheme,
            base_host,
            "/",
        )
    )
    active_from = form_text(form, prefix + "active_from")
    active_until = form_text(form, prefix + "active_until")
    if prefix + "active_window_shown" in form and not form_bool(form, prefix + "active_window"):
        # The "only during a time window" box is unchecked: ignore leftover
        # times (relevant without JavaScript, which otherwise clears them).
        active_from = active_until = ""
    # ``existing`` is the stored set as rendered into the form (a dict).
    stored = existing or {}
    return {
        "slot": index,
        "id": stored.get("id"),
        "name": form_text(form, prefix + "name"),
        "url": url,
        "url_display": safe_url,
        "url_scheme": scheme,
        "url_host": host,
        "url_path": parsed_path,
        "interval_seconds": form_minutes(
            form, prefix + "interval_minutes", 300, prefix + "interval_seconds"
        ),
        "offset_seconds": form_int(
            form,
            prefix + "offset_seconds",
            stored.get("offset_seconds", 0),
        ),
        "random_offset_seconds": form_int(form, prefix + "random_offset_seconds", 0),
        "active_from": active_from,
        "active_until": active_until,
        "local_filename_template": form_text(
            form, prefix + "local_filename_template", LOCAL_DEFAULT
        ),
        "archive_filename_template": form_text(
            form,
            prefix + "archive",
            stored.get("archive_filename_template") or "",
        ),
        "latest_filename": form_text(
            form,
            prefix + "latest",
            stored.get("latest_filename") or "",
        ),
        "enabled": form_bool(form, prefix + "enabled"),
    }


def _form_new(destinations: list[Destination]) -> dict:
    return {
        "id": None,
        "name": "",
        "url": "",
        "url_display": "",
        "url_scheme": "http",
        "url_host": "",
        "url_path": "/",
        "auth_type": "none",
        "username": "",
        "password": "",
        "token": "",
        "auth_param_name": "",
        "extra_headers": "{}",
        "verify_tls": True,
        "timeout_seconds": 20,
        "interval_seconds": 300,
        "offset_seconds": 0,
        "random_offset_seconds": 0,
        "active_from": "",
        "active_until": "",
        "enabled": True,
        "muted": False,
        "failure_threshold": 1,
        "recovery_threshold": 2,
        "stale_threshold": 0,
        "local_filename_template": LOCAL_DEFAULT,
        "fallback_mode": "every_slot",
        "keep_local_after_upload": False,
        "variants": [_variant_form(index) for index in range(1, MAX_VARIANTS + 1)],
        "links": _default_links(destinations),
        "has_password": False,
        "has_token": False,
        "fallback_exists": False,
        "clear_password": False,
        "clear_token": False,
        "clear_fallback": False,
    }


def _form_from_camera(camera: Camera, destinations: list[Destination]) -> dict:
    links = _default_links(destinations)
    for link in camera.destination_links:
        links[link.destination_id] = {
            "enabled": link.enabled,
            "remote_dir_template": link.remote_dir_template,
            "archive_filename_template": link.archive_filename_template or "",
            "latest_filename": link.latest_filename or "",
        }
    safe_url = safe_camera_url(camera.url)
    url_scheme, url_host, url_path = split_camera_url(safe_url)
    variants = [
        _variant_form(index, variant=variant)
        for index, variant in enumerate(camera.variants, start=1)
    ]
    if not variants:
        variants = [
            _variant_form(
                1,
                url=camera.url,
                interval_seconds=camera.interval_seconds,
                offset_seconds=camera.offset_seconds,
                random_offset_seconds=camera.random_offset_seconds,
                active_from=camera.active_from or "",
                active_until=camera.active_until or "",
                local_filename_template=camera.local_filename_template,
                enabled=True,
            )
        ]
    while len(variants) < MAX_VARIANTS:
        variants.append(_variant_form(len(variants) + 1))
    return {
        "id": camera.id,
        "name": camera.name,
        "url": safe_url,
        "url_display": safe_url,
        "url_scheme": url_scheme,
        "url_host": url_host,
        "url_path": url_path,
        "auth_type": camera.auth_type,
        "username": camera.username or "",
        "password": "",
        "token": "",
        "auth_param_name": camera.auth_param_name or "",
        "extra_headers": json.dumps(camera.extra_headers or {}, indent=2),
        "verify_tls": camera.verify_tls,
        "timeout_seconds": camera.timeout_seconds,
        "interval_seconds": camera.interval_seconds,
        "offset_seconds": camera.offset_seconds,
        "random_offset_seconds": camera.random_offset_seconds,
        "active_from": camera.active_from or "",
        "active_until": camera.active_until or "",
        "enabled": camera.enabled,
        "muted": camera.muted,
        "failure_threshold": camera.failure_threshold,
        "recovery_threshold": camera.recovery_threshold,
        "stale_threshold": camera.stale_threshold,
        "local_filename_template": camera.local_filename_template,
        "fallback_mode": camera.fallback_mode,
        "keep_local_after_upload": camera.keep_local_after_upload,
        "variants": variants,
        "links": links,
        "has_password": bool(camera.password_enc),
        "has_token": bool(camera.token_enc),
        "fallback_exists": bool(camera.fallback_image),
        "clear_password": False,
        "clear_token": False,
        "clear_fallback": False,
    }


def _form_from_request(form, destinations: list[Destination], current: dict) -> dict:
    links = {}
    for destination in destinations:
        prefix = f"link_{destination.id}_"
        archive = form_text(form, prefix + "archive", "")
        latest = form_text(form, prefix + "latest", "")
        if prefix + "modes" in form:
            # The form shows two choices ("Latest image", "All images"); an
            # unticked choice means "do not upload this", whatever the name field holds.
            archive = (archive or ARCHIVE_DEFAULT) if form_bool(form, prefix + "archive_on") else ""
            latest = (latest or LATEST_DEFAULT) if form_bool(form, prefix + "latest_on") else ""
        links[destination.id] = {
            "enabled": form_bool(form, prefix + "enabled"),
            "remote_dir_template": form_text(form, prefix + "remote", "{camera_slug}"),
            "archive_filename_template": archive,
            "latest_filename": latest,
        }
    if any(key in form for key in ("url_scheme", "url_host", "url_path")):
        url_scheme = form_text(form, "url_scheme", "http")
        url_host = form_text(form, "url_host")
        url_path = form_text(form, "url_path", "/")
        url = compose_camera_url(url_scheme, url_host, url_path)
    else:
        url = form_text(form, "url")
        url_scheme, url_host, url_path = split_camera_url(url) if url else ("http", "", "/")

    current_variants = [item for item in current.get("variants", []) if item.get("id")]
    variants_by_id = {item["id"]: item for item in current_variants}
    variants: list[dict] = []
    if any(key.startswith("variant_") for key in form):
        for index in range(1, MAX_VARIANTS + 1):
            prefix = f"variant_{index}_"
            if not any(key.startswith(prefix) for key in form):
                continue
            existing = None
            raw_id = str(form.get(f"variant_{index}_id", "")).strip()
            if raw_id:
                try:
                    existing = variants_by_id.get(int(raw_id))
                except ValueError:
                    existing = None
            item = _variant_from_request(form, index, existing, url_scheme, url_host)
            raw_path = form_text(form, prefix + "path", "/").strip("/")
            raw_url = form_text(form, prefix + "url")
            if (
                item["id"] is None
                and not item["enabled"]
                and not item["name"]
                and not raw_path
                and not raw_url
            ):
                continue
            variants.append(item)
    else:
        first = current_variants[0] if current_variants else None
        safe_legacy_url = safe_camera_url(url) if url else ""
        legacy_scheme, legacy_host, legacy_path = (
            split_camera_url(safe_legacy_url) if safe_legacy_url else ("http", "", "/")
        )
        variants.append(
            {
                "slot": 1,
                "id": first["id"] if first is not None else None,
                "name": first["name"] if first is not None else "Default",
                "url": url,
                "url_display": safe_legacy_url,
                "url_scheme": legacy_scheme,
                "url_host": legacy_host,
                "url_path": legacy_path,
                "interval_seconds": form_minutes(form, "interval_minutes", 300, "interval_seconds"),
                "offset_seconds": form_int(form, "offset_seconds", 0),
                "random_offset_seconds": form_int(form, "random_offset_seconds", 0),
                "active_from": form_text(form, "active_from"),
                "active_until": form_text(form, "active_until"),
                "local_filename_template": form_text(
                    form, "local_filename_template", LOCAL_DEFAULT
                ),
                "archive_filename_template": "",
                "latest_filename": "",
                "enabled": True,
            }
        )

    if variants:
        enabled_variants = [item for item in variants if item["enabled"]]
        primary = enabled_variants[0] if enabled_variants else variants[0]
        url = primary["url"]
        url_scheme, url_host, url_path = (
            split_camera_url(url)
            if url
            else (
                url_scheme,
                url_host,
                "/",
            )
        )

    return {
        "id": current.get("id"),
        "name": form_text(form, "name"),
        "url": url,
        "url_display": safe_camera_url(url) if url else "",
        "url_scheme": url_scheme,
        "url_host": url_host,
        "url_path": url_path,
        "auth_type": form_text(form, "auth_type", "none"),
        "username": form_text(form, "username"),
        "password": str(form.get("password", "")),
        "token": str(form.get("token", "")),
        "auth_param_name": form_text(form, "auth_param_name"),
        "extra_headers": form_text(form, "extra_headers", "{}"),
        "verify_tls": form_bool(form, "verify_tls"),
        "timeout_seconds": form_int(form, "timeout_seconds", 20),
        "interval_seconds": form_minutes(form, "interval_minutes", 300, "interval_seconds"),
        "offset_seconds": form_int(form, "offset_seconds", 0),
        "random_offset_seconds": form_int(form, "random_offset_seconds", 0),
        "active_from": form_text(form, "active_from"),
        "active_until": form_text(form, "active_until"),
        "enabled": form_bool(form, "enabled"),
        "muted": form_bool(form, "muted"),
        "failure_threshold": form_int(form, "failure_threshold", 1),
        "recovery_threshold": form_int(form, "recovery_threshold", 2),
        "stale_threshold": form_int(form, "stale_threshold", 0),
        "local_filename_template": form_text(form, "local_filename_template", LOCAL_DEFAULT),
        "fallback_mode": form_text(form, "fallback_mode", "every_slot"),
        "keep_local_after_upload": form_bool(form, "keep_local_after_upload"),
        "variants": variants,
        "links": links,
        "has_password": current.get("has_password", False)
        and not form_bool(form, "clear_password"),
        "has_token": current.get("has_token", False) and not form_bool(form, "clear_token"),
        "fallback_exists": current.get("fallback_exists", False)
        and not form_bool(form, "clear_fallback"),
        "clear_password": form_bool(form, "clear_password"),
        "clear_token": form_bool(form, "clear_token"),
        "clear_fallback": form_bool(form, "clear_fallback"),
    }


def _validate(
    db: Session, data: dict, camera_id: int | None
) -> tuple[dict, dict[int, Destination]]:
    if not data["name"]:
        raise FieldError("Name is required.", "name")
    clash = db.scalar(
        select(Camera).where(Camera.name == data["name"], Camera.id != (camera_id or -1))
    )
    if clash is not None:
        raise FieldError("A camera with this name already exists.", "name")
    if data["auth_type"] not in AUTH_TYPES:
        raise FieldError("Unknown authentication type.", "auth_type")
    if data["auth_type"] in {"basic", "digest"} and not data["username"]:
        raise FieldError("Username is required for basic/digest authentication.", "username")
    if data["auth_type"] in {"bearer", "header", "query"}:
        if not data["auth_param_name"] and data["auth_type"] != "bearer":
            raise FieldError("A header or query parameter name is required.", "auth_param_name")
        if not data["token"] and not data["has_token"]:
            raise FieldError("A token is required for this authentication type.", "token")
    if data["clear_token"]:
        data["has_token"] = False

    if not 1 <= data["failure_threshold"] <= 100:
        raise FieldError("Failure threshold must be between 1 and 100.", "failure_threshold")
    if not 1 <= data["recovery_threshold"] <= 100:
        raise FieldError("Recovery threshold must be between 1 and 100.", "recovery_threshold")
    if not 0 <= data["stale_threshold"] <= 10000:
        raise FieldError("Stale threshold must be between 0 and 10000.", "stale_threshold")
    if data["fallback_mode"] not in FALLBACK_MODES:
        raise FieldError("Unknown fallback mode.", "fallback_mode")
    if not 1 <= data["timeout_seconds"] <= 30:
        raise FieldError("Request timeout must be between 1 and 30 seconds.", "timeout_seconds")

    try:
        data["extra_headers_obj"] = _parse_extra_headers(data["extra_headers"])
    except ValueError as exc:
        raise FieldError(str(exc), "extra_headers") from exc

    enabled_variants = [variant for variant in data["variants"] if variant["enabled"]]
    if not enabled_variants:
        raise FieldError("Enable at least one parameter set.", "variant_1_enabled")
    if len(data["variants"]) > MAX_VARIANTS:
        raise ValueError(f"At most {MAX_VARIANTS} parameter sets are allowed.")
    if data["url_scheme"] not in {"http", "https"} or not data["url_host"]:
        raise FieldError("Camera address needs a protocol and an IP or hostname.", "url_host")
    base_origin = _url_origin(compose_camera_url(data["url_scheme"], data["url_host"], "/"))
    _check_secret_origin(db, data, camera_id, base_origin)

    settings = get_settings()
    camera_stub = SimpleNamespace(name=data["name"])
    seen_names: set[str] = set()
    destinations = {destination.id: destination for destination in _all_destinations(db)}
    remote_paths: dict[tuple[int, str], str] = {}
    for variant in enabled_variants:
        prefix = f"variant_{variant['slot']}_"
        variant_name = variant["name"].strip()
        if not variant_name:
            raise FieldError("Every enabled parameter set needs a name.", prefix + "name")
        key = variant_name.casefold()
        if key in seen_names:
            raise FieldError(
                f"A parameter set named '{variant_name}' already exists.", prefix + "name"
            )
        seen_names.add(key)
        parts = urlsplit(variant["url"])
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise FieldError(
                f"Parameter set '{variant_name}' needs an absolute http:// or https:// URL.",
                prefix + "path",
            )
        if parts.username or parts.password:
            raise FieldError(
                f"Parameter set '{variant_name}' must not contain credentials in its URL.",
                prefix + "path",
            )
        if _url_origin(variant["url"]) != base_origin:
            raise FieldError(
                f"Parameter set '{variant_name}' must use the camera address configured above.",
                prefix + "path",
            )
        interval_seconds = int(variant["interval_seconds"])
        if interval_seconds < 10:
            raise FieldError(
                f"Parameter set '{variant_name}': interval must be at least 10 seconds.",
                prefix + "interval_minutes",
            )
        if variant["offset_seconds"] < 0 or variant["offset_seconds"] >= interval_seconds:
            raise FieldError(
                f"Parameter set '{variant_name}': offset must be between 0 and interval-1 seconds.",
                prefix + "offset_seconds",
            )
        if (
            variant["random_offset_seconds"] < 0
            or variant["random_offset_seconds"] >= interval_seconds
        ):
            raise FieldError(
                f"Parameter set '{variant_name}': random delay must be between 0 and "
                "interval-1 seconds.",
                prefix + "random_offset_seconds",
            )
        if data["timeout_seconds"] + variant["random_offset_seconds"] >= interval_seconds:
            # Otherwise a slow capture overlaps the next slot, which the
            # scheduler then silently skips.
            raise FieldError(
                f"Parameter set '{variant_name}': request timeout "
                f"({data['timeout_seconds']} s) plus random delay "
                f"({variant['random_offset_seconds']} s) must be shorter than the "
                f"interval ({interval_seconds} s).",
                prefix + "random_offset_seconds"
                if variant["random_offset_seconds"]
                else prefix + "interval_minutes",
            )
        if bool(variant["active_from"]) != bool(variant["active_until"]):
            raise FieldError(
                f"Parameter set '{variant_name}': set both active-from and active-until, "
                "or neither.",
                prefix + "active_from",
            )
        if variant["active_from"]:
            if (
                timeslots.parse_hhmm(variant["active_from"]) is None
                or timeslots.parse_hhmm(variant["active_until"]) is None
            ):
                raise FieldError(
                    f"Parameter set '{variant_name}': active hours must use HH:MM.",
                    prefix + "active_from",
                )

        variant_stub = SimpleNamespace(
            name=variant_name,
            local_filename_template=variant["local_filename_template"],
            archive_filename_template=variant["archive_filename_template"] or None,
            latest_filename=variant["latest_filename"] or None,
        )
        try:
            timeslots.render_local_relative(camera_stub, utcnow(), settings.zone, variant_stub)
        except ValueError as exc:
            raise FieldError(
                f"Parameter set '{variant_name}': {exc}", prefix + "local_filename_template"
            ) from exc

        for destination_id, item in data["links"].items():
            if not item["enabled"]:
                continue
            destination = destinations.get(destination_id)
            if destination is None:
                raise ValueError("Unknown destination in link list.")
            if destination.protocol in MESSAGE_PROTOCOLS:
                continue  # no files: the newest image is sent as a message
            if not item["archive_filename_template"] and not item["latest_filename"]:
                raise FieldError(
                    f"'{destination.name}': choose what to send – the latest image, "
                    "all images, or both.",
                    f"link_{destination_id}_latest_on",
                )
            link_stub = SimpleNamespace(
                remote_dir_template=item["remote_dir_template"],
                archive_filename_template=item["archive_filename_template"] or None,
                latest_filename=item["latest_filename"] or None,
            )
            try:
                archive = timeslots.archive_path_for(
                    destination,
                    link_stub,
                    camera_stub,
                    utcnow(),
                    settings.zone,
                    variant_stub,
                )
                latest = timeslots.latest_path_for(
                    destination,
                    link_stub,
                    camera_stub,
                    utcnow(),
                    settings.zone,
                    variant_stub,
                )
            except ValueError as exc:
                raise FieldError(
                    f"Parameter set '{variant_name}' / destination '{destination.name}': {exc}",
                    f"link_{destination_id}_remote",
                ) from exc
            for kind, path in (("archive", archive), ("latest", latest)):
                if not path:
                    continue
                other = remote_paths.get((destination_id, path))
                if other is not None:
                    raise FieldError(
                        f"Parameter sets '{other}' and '{variant_name}' would overwrite the "
                        f"same {kind} file on '{destination.name}' ({path}). Add "
                        "{variant_slug} to the filename or set a per-set filename.",
                        f"link_{destination_id}_{kind}",
                    )
                remote_paths[(destination_id, path)] = variant_name
    return data, destinations


def _check_secret_origin(
    db: Session, data: dict, camera_id: int | None, base_origin: tuple[str, str, int]
) -> None:
    """Stored credentials must not silently follow a changed camera address.

    Otherwise anyone with a (stolen) session could point the camera at their own
    server and receive the stored password or token with the next capture.
    """
    if camera_id is None:
        return
    camera = db.get(Camera, camera_id)
    if camera is None:
        return
    if _url_origin(camera.url) == base_origin:
        return
    if camera.password_enc and not data["password"] and not data["clear_password"]:
        raise FieldError(
            "The camera address changed: enter the password again (or remove the stored one).",
            "password",
        )
    if camera.token_enc and not data["token"] and not data["clear_token"]:
        raise FieldError(
            "The camera address changed: enter the token again (or remove the stored one).",
            "token",
        )


def _link_previews(
    data: dict, destinations: dict[int, Destination], settings
) -> dict[int, list[dict]]:
    now = utcnow()
    camera_stub = SimpleNamespace(name=data.get("name") or "camera")
    enabled_variants = [variant for variant in data["variants"] if variant["enabled"]]
    previews: dict[int, list[dict]] = {}
    for destination_id, item in data["links"].items():
        if not item["enabled"]:
            continue
        destination = destinations.get(destination_id)
        if destination is None or destination.protocol in MESSAGE_PROTOCOLS:
            continue
        rows: list[dict] = []
        for variant in enabled_variants:
            variant_stub = SimpleNamespace(
                name=variant["name"] or f"Set {variant['slot']}",
                local_filename_template=variant["local_filename_template"],
                archive_filename_template=variant["archive_filename_template"] or None,
                latest_filename=variant["latest_filename"] or None,
            )
            row = {
                "variant": variant_stub.name,
                "local": None,
                "archive": None,
                "latest": None,
                "error": None,
            }
            link_stub = SimpleNamespace(
                remote_dir_template=item["remote_dir_template"],
                archive_filename_template=item["archive_filename_template"] or None,
                latest_filename=item["latest_filename"] or None,
            )
            try:
                row["local"] = timeslots.render_local_relative(
                    camera_stub, now, settings.zone, variant_stub
                )
                row["archive"] = timeslots.archive_path_for(
                    destination, link_stub, camera_stub, now, settings.zone, variant_stub
                )
                row["latest"] = timeslots.latest_path_for(
                    destination, link_stub, camera_stub, now, settings.zone, variant_stub
                )
            except Exception as exc:
                row["error"] = redact_text(str(exc))
            rows.append(row)
        seen: dict[str, str] = {}
        for row in rows:
            for kind in ("archive", "latest"):
                path = row[kind]
                if not path or row["error"]:
                    continue
                if path in seen:
                    row["error"] = (
                        f"{kind} file {path} is the same as for '{seen[path]}'; "
                        "add {variant_slug} or set a per-set filename"
                    )
                else:
                    seen[path] = row["variant"]
        previews[destination_id] = rows
    return previews


def _apply(camera: Camera, data: dict, db: Session, destinations: dict[int, Destination]) -> None:
    camera.name = data["name"]
    camera.auth_type = data["auth_type"]
    camera.username = data["username"] or None
    camera.auth_param_name = data["auth_param_name"] or None
    camera.extra_headers = data["extra_headers_obj"]
    camera.verify_tls = data["verify_tls"]
    camera.timeout_seconds = data["timeout_seconds"]
    camera.enabled = data["enabled"]
    camera.muted = data["muted"]
    camera.failure_threshold = data["failure_threshold"]
    camera.recovery_threshold = data["recovery_threshold"]
    camera.stale_threshold = data["stale_threshold"]
    camera.fallback_mode = data["fallback_mode"]
    camera.keep_local_after_upload = data["keep_local_after_upload"]

    existing_variants = {variant.id: variant for variant in camera.variants}
    for item in data["variants"]:
        variant = existing_variants.get(item["id"]) if item["id"] else None
        if variant is None:
            variant = CameraVariant(camera=camera)
            db.add(variant)
        variant.name = item["name"].strip() or f"Set {item['slot']}"
        variant.url = item["url"]
        variant.interval_seconds = int(item["interval_seconds"])
        variant.offset_seconds = int(item["offset_seconds"])
        variant.random_offset_seconds = int(item["random_offset_seconds"])
        variant.active_from = item["active_from"] or None
        variant.active_until = item["active_until"] or None
        variant.local_filename_template = item["local_filename_template"]
        variant.archive_filename_template = item["archive_filename_template"] or None
        variant.latest_filename = item["latest_filename"] or None
        variant.enabled = bool(item["enabled"])

    enabled_variants = [item for item in data["variants"] if item["enabled"]]
    primary = enabled_variants[0] if enabled_variants else data["variants"][0]
    camera.url = primary["url"]
    camera.interval_seconds = int(primary["interval_seconds"])
    camera.offset_seconds = int(primary["offset_seconds"])
    camera.random_offset_seconds = int(primary["random_offset_seconds"])
    camera.active_from = primary["active_from"] or None
    camera.active_until = primary["active_until"] or None
    camera.local_filename_template = primary["local_filename_template"]

    settings = get_settings()
    if data["password"]:
        camera.password_enc = encrypt(settings, data["password"])
    elif data["clear_password"]:
        camera.password_enc = None
    if data["token"]:
        camera.token_enc = encrypt(settings, data["token"])
    elif data["clear_token"]:
        camera.token_enc = None

    existing = {link.destination_id: link for link in camera.destination_links}
    for destination_id, item in data["links"].items():
        destination = destinations[destination_id]
        if not item["enabled"]:
            if destination_id in existing:
                db.delete(existing[destination_id])
            continue
        link = existing.get(destination_id)
        if link is None:
            link = CameraDestination(camera=camera, destination=destination)
            db.add(link)
        link.enabled = True
        link.remote_dir_template = item["remote_dir_template"]
        link.archive_filename_template = item["archive_filename_template"] or None
        link.latest_filename = item["latest_filename"] or None


async def read_fallback_upload(form) -> PreparedImage | None:
    """Read and decode an uploaded fallback image.

    Runs before anything is written to the database: awaiting file I/O while a
    write transaction is open would hold the SQLite lock and stall captures.
    """
    upload = form.get("fallback_image")
    if upload is None or not getattr(upload, "filename", ""):
        return None
    raw = await upload.read(MAX_FALLBACK_BYTES + 1)
    if len(raw) > MAX_FALLBACK_BYTES:
        raise FieldError("Fallback image must be smaller than 10 MB.", "fallback_image")
    try:
        async with image_limit():
            return await asyncio.to_thread(prepare_image, raw)
    except ValueError as exc:
        raise FieldError(f"Fallback image: {exc}", "fallback_image") from exc


def _apply_fallback_upload(form, camera: Camera, prepared: PreparedImage | None) -> None:
    settings = get_settings()
    if prepared is not None:
        camera.fallback_image = storage.save_fallback_image(settings, camera.id, prepared.data)
    elif form_bool(form, "clear_fallback"):
        storage.delete_fallback_image(settings, camera.id)
        camera.fallback_image = None


def _preview_runtime(db: Session, form) -> CameraRuntime:
    """Build an unsaved runtime for the live preview/test endpoint."""
    settings = get_settings()
    # "Test this set" sends the set's full URL; the form's base address fields
    # (protocol, host) are only a fallback without it.
    url = form_text(form, "url")
    if not url and any(key in form for key in ("url_scheme", "url_host", "url_path")):
        url = compose_camera_url(
            form_text(form, "url_scheme", "http"),
            form_text(form, "url_host"),
            form_text(form, "url_path", "/"),
        )
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("URL must be an absolute http:// or https:// URL.")
    if parts.username or parts.password:
        raise ValueError("Do not put credentials in the URL; use Authentication instead.")

    auth_type = form_text(form, "auth_type", "none")
    if auth_type not in AUTH_TYPES:
        raise ValueError("Unknown authentication type.")
    username = form_text(form, "username") or None
    token = str(form.get("token", ""))
    password = str(form.get("password", ""))
    auth_param_name = form_text(form, "auth_param_name") or None
    if auth_type in {"basic", "digest"} and not username:
        raise ValueError("Username is required for basic/digest authentication.")
    if auth_type in {"header", "query"} and not auth_param_name:
        raise ValueError("A header or query parameter name is required.")

    camera = None
    raw_id = str(form.get("camera_id", "")).strip()
    if raw_id:
        try:
            camera = db.get(Camera, int(raw_id))
        except ValueError:
            camera = None

    origins: set[tuple[str, str, int]] = set()
    if camera is not None:
        origins.add(_url_origin(camera.url))
        origins.update(_url_origin(variant.url) for variant in camera.variants if variant.url)
    same_origin = camera is not None and _url_origin(url) in origins
    password_enc = None
    if password:
        password_enc = encrypt(settings, password)
    elif camera is not None and same_origin and not form_bool(form, "clear_password"):
        password_enc = camera.password_enc
    elif camera is not None and camera.password_enc and not form_bool(form, "clear_password"):
        raise ValueError("Camera address changed; re-enter the stored password.")
    token_enc = None
    if token:
        token_enc = encrypt(settings, token)
    elif camera is not None and same_origin and not form_bool(form, "clear_token"):
        token_enc = camera.token_enc
    elif camera is not None and camera.token_enc and not form_bool(form, "clear_token"):
        raise ValueError("Camera address changed; re-enter the stored token.")
    if auth_type in {"bearer", "header", "query"} and not token_enc:
        raise ValueError("A token is required for this authentication type.")

    return CameraRuntime(
        id=camera.id if camera is not None else 0,
        name=form_text(form, "name") or "preview",
        url=url,
        auth_type=auth_type,
        username=username,
        password_enc=password_enc,
        token_enc=token_enc,
        auth_param_name=auth_param_name,
        extra_headers=_parse_extra_headers(form_text(form, "extra_headers", "{}")),
        verify_tls=form_bool(form, "verify_tls"),
        timeout_seconds=min(30, max(1, form_int(form, "timeout_seconds", 20))),
    )


@router.post("/cameras/link-preview", name="camera_link_preview")
async def camera_link_preview(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destinations = {destination.id: destination for destination in _all_destinations(db)}
    camera = None
    raw_id = str(form.get("camera_id", "")).strip()
    if raw_id:
        try:
            camera = db.get(Camera, int(raw_id))
        except ValueError:
            camera = None
    current = (
        _form_from_camera(camera, list(destinations.values()))
        if camera is not None
        else _form_new(list(destinations.values()))
    )
    try:
        data = _form_from_request(form, list(destinations.values()), current)
        previews = _link_previews(data, destinations, get_settings())
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        log.exception("could not render camera link preview")
        return JSONResponse(
            {"error": "Could not render preview paths. Check the patterns."},
            status_code=400,
        )
    return JSONResponse(
        {"destinations": {str(destination_id): rows for destination_id, rows in previews.items()}}
    )


@router.post("/cameras/preview", name="camera_preview")
async def camera_preview(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    try:
        runtime = _preview_runtime(db, form)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    settings = get_settings()
    result = await fetch_snapshot(runtime, settings)
    if not result.ok:
        return JSONResponse(
            {"error": redact_text(result.error or "camera fetch failed")},
            status_code=502,
        )
    try:
        async with image_limit():
            prepared = await asyncio.to_thread(prepare_image, result.data or b"")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return Response(
        content=prepared.data,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-WCM-Duration-Ms": str(result.duration_ms),
            "X-WCM-Status": str(result.status_code or ""),
            "X-WCM-Bytes": str(len(prepared.data)),
        },
    )


@router.get("/cameras", response_class=HTMLResponse, name="cameras")
async def cameras_view(request: Request, db: Session = Depends(get_db)):
    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    return render(
        request,
        "cameras.html",
        cameras=cameras,
        latest={camera.id: latest_snapshot(db, camera.id) for camera in cameras},
    )


@router.get("/cameras/new", response_class=HTMLResponse, name="camera_new")
async def camera_new(request: Request, db: Session = Depends(get_db)):
    destinations = _all_destinations(db)
    form_data = _form_new(destinations)
    return render(
        request,
        "camera_form.html",
        form=form_data,
        destinations=destinations,
        camera=None,
        link_previews=_link_previews(
            form_data, {destination.id: destination for destination in destinations}, get_settings()
        ),
    )


@router.post("/cameras/new", response_class=HTMLResponse, name="camera_create")
async def camera_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destinations = _all_destinations(db)
    data = _form_new(destinations)
    try:
        data = _form_from_request(form, destinations, data)
        data, destination_map = _validate(db, data, None)
        fallback = await read_fallback_upload(form)
        camera = Camera()
        _apply(camera, data, db, destination_map)
        db.add(camera)
        db.flush()
        _apply_fallback_upload(form, camera, fallback)
        db.commit()
        reschedule_camera(camera.id)
        first_capture = camera.enabled
        if first_capture:
            _start_capture(camera)
        flash(
            request,
            f"Camera '{camera.name}' created."
            + (
                " A first test capture is running; its image appears below."
                if first_capture
                else ""
            ),
        )
        _warn_root_paths(request, data)
        return redirect_to(request, f"/cameras/{camera.id}/edit")
    except ValueError as exc:
        db.rollback()
        return _render_form_error(request, data, destinations, None, exc)


def _warn_root_paths(request: Request, data: dict) -> None:
    """A set that requests only '/' usually means the snapshot path was forgotten."""
    names = [
        variant["name"]
        for variant in data["variants"]
        if variant["enabled"]
        and urlsplit(variant["url"]).path in ("", "/")
        and not urlsplit(variant["url"]).query
    ]
    if names:
        flash(
            request,
            f"Parameter set {', '.join(repr(name) for name in names)} requests the camera's "
            "root path '/'. Most cameras serve snapshots under a specific path; use "
            "“Test this set” to check.",
            "warn",
        )


@router.get("/cameras/{camera_id}/edit", response_class=HTMLResponse, name="camera_edit")
async def camera_edit(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    destinations = _all_destinations(db)
    form_data = _form_from_camera(camera, destinations)
    return render(
        request,
        "camera_form.html",
        form=form_data,
        destinations=destinations,
        camera=camera,
        latest=latest_snapshot(db, camera.id),
        link_previews=_link_previews(
            form_data, {destination.id: destination for destination in destinations}, get_settings()
        ),
    )


@router.post("/cameras/{camera_id}/edit", response_class=HTMLResponse, name="camera_update")
async def camera_update(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    form = await request.form()
    verify_csrf(request, form)
    destinations = _all_destinations(db)
    current = _form_from_camera(camera, destinations)
    data = current
    try:
        data = _form_from_request(form, destinations, current)
        data, destination_map = _validate(db, data, camera_id)
        fallback = await read_fallback_upload(form)
        _apply(camera, data, db, destination_map)
        _apply_fallback_upload(form, camera, fallback)
        db.commit()
        reschedule_camera(camera.id)
        flash(request, f"Camera '{camera.name}' updated.")
        _warn_root_paths(request, data)
        return redirect_to(request, "/cameras")
    except ValueError as exc:
        db.rollback()
        camera = db.get(Camera, camera_id)
        return _render_form_error(request, data, destinations, camera, exc)


def _render_form_error(request: Request, data: dict, destinations, camera, exc: ValueError):
    field = exc.field if isinstance(exc, FieldError) else None
    message = str(exc)
    if data.get("password") or data.get("token"):
        message += " Secret fields and file uploads are not kept: enter them again."
    return render(
        request,
        "camera_form.html",
        form=data,
        destinations=destinations,
        camera=camera,
        latest=None,
        link_previews=_link_previews(
            data,
            {destination.id: destination for destination in destinations},
            get_settings(),
        ),
        error=message,
        error_field=field,
        status_code=400,
    )


@router.post("/cameras/{camera_id}/delete", name="camera_delete")
async def camera_delete(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    confirm = confirmation_page(
        request,
        form,
        title=f"Delete camera '{camera.name}'?",
        message="The camera, its parameter sets, its cached snapshots and its images "
        "queued for destinations are deleted.",
        button="Delete camera",
        cancel="/cameras",
    )
    if confirm is not None:
        return confirm
    name = camera.name
    settings = get_settings()
    paths = storage.camera_file_paths(db, camera)
    unschedule_camera(camera.id)
    db.delete(camera)
    db.commit()
    for relative in paths:
        storage.delete_local_file(settings, relative)
    storage.delete_fallback_image(settings, camera.id)
    storage.delete_preview_image(settings, camera.id)
    flash(request, f"Camera '{name}' deleted.", "warn")
    return redirect_to(request, "/cameras")


@router.post("/cameras/{camera_id}/test", name="camera_test")
async def camera_test(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    count = _start_capture(camera)
    suffix = f" ({count} parameter sets)" if count > 1 else ""
    next_path = safe_next(str(form.get("next", "")) or f"/cameras/{camera.id}/edit")
    flash(
        request,
        f"Capture for '{camera.name}' started{suffix}. "
        "Reload the page in a few seconds to see the new image.",
    )
    return redirect_to(request, next_path)


def _start_capture(camera: Camera) -> int:
    variants = [variant for variant in camera.variants if variant.enabled]
    if variants:
        for variant in variants:
            spawn_capture(camera.id, trigger="manual", variant_id=variant.id)
        return len(variants)
    spawn_capture(camera.id, trigger="manual")
    return 1


@router.post("/cameras/{camera_id}/duplicate", name="camera_duplicate")
async def camera_duplicate(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    original = db.get(Camera, camera_id)
    if original is None:
        raise HTTPException(404, "Camera not found")
    name = _unique_name(db, f"{original.name} copy")
    clone = Camera(
        name=name,
        url=original.url,
        auth_type=original.auth_type,
        username=original.username,
        password_enc=original.password_enc,
        token_enc=original.token_enc,
        auth_param_name=original.auth_param_name,
        extra_headers=dict(original.extra_headers or {}),
        verify_tls=original.verify_tls,
        timeout_seconds=original.timeout_seconds,
        interval_seconds=original.interval_seconds,
        offset_seconds=original.offset_seconds,
        random_offset_seconds=original.random_offset_seconds,
        active_from=original.active_from,
        active_until=original.active_until,
        enabled=False,
        muted=original.muted,
        failure_threshold=original.failure_threshold,
        recovery_threshold=original.recovery_threshold,
        stale_threshold=original.stale_threshold,
        local_filename_template=original.local_filename_template,
        fallback_mode=original.fallback_mode,
        keep_local_after_upload=original.keep_local_after_upload,
    )
    db.add(clone)
    db.flush()
    if original.fallback_image:
        source = get_settings().fallback_dir / original.fallback_image
        if source.exists():
            clone.fallback_image = storage.save_fallback_image(
                get_settings(), clone.id, source.read_bytes()
            )
    if original.variants:
        for variant in original.variants:
            db.add(
                CameraVariant(
                    camera=clone,
                    name=variant.name,
                    url=variant.url,
                    interval_seconds=variant.interval_seconds,
                    offset_seconds=variant.offset_seconds,
                    random_offset_seconds=variant.random_offset_seconds,
                    active_from=variant.active_from,
                    active_until=variant.active_until,
                    local_filename_template=variant.local_filename_template,
                    archive_filename_template=variant.archive_filename_template,
                    latest_filename=variant.latest_filename,
                    enabled=variant.enabled,
                )
            )
    else:
        db.add(
            CameraVariant(
                camera=clone,
                name="Default",
                url=original.url,
                interval_seconds=original.interval_seconds,
                offset_seconds=original.offset_seconds,
                random_offset_seconds=original.random_offset_seconds,
                active_from=original.active_from,
                active_until=original.active_until,
                local_filename_template=original.local_filename_template,
                enabled=original.enabled,
            )
        )
    for link in original.destination_links:
        db.add(
            CameraDestination(
                camera=clone,
                destination_id=link.destination_id,
                enabled=link.enabled,
                remote_dir_template=link.remote_dir_template,
                archive_filename_template=link.archive_filename_template,
                latest_filename=link.latest_filename,
            )
        )
    db.commit()
    flash(request, f"Camera duplicated as '{clone.name}' (disabled).")
    return redirect_to(request, f"/cameras/{clone.id}/edit")


def _unique_name(db: Session, base: str) -> str:
    candidate = base
    suffix = 2
    while db.scalar(select(Camera.id).where(Camera.name == candidate)):
        candidate = f"{base} {suffix}"
        suffix += 1
    return candidate


@router.get("/cameras/{camera_id}/placeholder.jpg", name="camera_placeholder")
async def camera_placeholder(camera_id: int, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    name, fallback = camera.name, camera.fallback_image
    db.close()
    return await placeholder_response(name, fallback)


@router.get("/cameras/{camera_id}/latest.jpg", name="camera_latest")
async def camera_latest(camera_id: int, db: Session = Depends(get_db)):
    settings = get_settings()
    snapshot = latest_snapshot(db, camera_id)
    if snapshot is None:
        raise HTTPException(404, "No snapshot available")
    # The preview copy survives upload cleanup; older installs fall back to the payload.
    path = storage.preview_path(settings, camera_id)
    if not path.exists():
        cached = db.scalars(
            select(Snapshot.local_path)
            .where(Snapshot.camera_id == camera_id, Snapshot.local_path.is_not(None))
            .order_by(Snapshot.captured_at.desc(), Snapshot.id.desc())
            .limit(1)
        ).first()
        path = storage.local_file_path(settings, cached)
    if path is None or not path.exists():
        raise HTTPException(404, "Snapshot file is unavailable")
    return FileResponse(path, media_type="image/jpeg")
