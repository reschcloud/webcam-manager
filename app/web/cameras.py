from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage, timeslots
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..imaging import prepare_image
from ..models import Camera, CameraDestination, Destination
from ..scheduler import next_run_for, reschedule_camera, spawn_capture, unschedule_camera
from ..stats import latest_snapshot
from ..util import utcnow
from .common import (
    flash,
    form_bool,
    form_int,
    form_text,
    redirect_to,
    render,
    safe_next,
    verify_csrf,
)

router = APIRouter()

AUTH_TYPES = {"none", "basic", "digest", "bearer", "query", "header"}
FALLBACK_MODES = {"off", "once", "every_slot"}
LOCAL_DEFAULT = "{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg"
ARCHIVE_DEFAULT = "{camera_slug}_{timestamp:%Y%m%d-%H%M%S}.jpg"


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


def _form_new(destinations: list[Destination]) -> dict:
    return {
        "id": None,
        "name": "",
        "url": "",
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
    return {
        "id": camera.id,
        "name": camera.name,
        "url": camera.url,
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
        links[destination.id] = {
            "enabled": form_bool(form, f"link_{destination.id}_enabled"),
            "remote_dir_template": form_text(
                form, f"link_{destination.id}_remote", "{camera_slug}"
            ),
            "archive_filename_template": form_text(form, f"link_{destination.id}_archive", ""),
            "latest_filename": form_text(form, f"link_{destination.id}_latest", ""),
        }
    return {
        "id": current.get("id"),
        "name": form_text(form, "name"),
        "url": form_text(form, "url"),
        "auth_type": form_text(form, "auth_type", "none"),
        "username": form_text(form, "username"),
        "password": str(form.get("password", "")),
        "token": str(form.get("token", "")),
        "auth_param_name": form_text(form, "auth_param_name"),
        "extra_headers": form_text(form, "extra_headers", "{}"),
        "verify_tls": form_bool(form, "verify_tls"),
        "timeout_seconds": form_int(form, "timeout_seconds", 20),
        "interval_seconds": form_int(form, "interval_seconds", 300),
        "offset_seconds": form_int(form, "offset_seconds", 0),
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
        raise ValueError("Name is required.")
    clash = db.scalar(
        select(Camera).where(Camera.name == data["name"], Camera.id != (camera_id or -1))
    )
    if clash is not None:
        raise ValueError("A camera with this name already exists.")
    parts = urlsplit(data["url"])
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("URL must be an absolute http:// or https:// URL.")
    if data["auth_type"] not in AUTH_TYPES:
        raise ValueError("Unknown authentication type.")
    if data["auth_type"] in {"basic", "digest"} and not data["username"]:
        raise ValueError("Username is required for basic/digest authentication.")
    if data["auth_type"] in {"bearer", "header", "query"}:
        if not data["auth_param_name"] and data["auth_type"] != "bearer":
            raise ValueError("A header or query parameter name is required.")
        if not data["token"] and not data["has_token"]:
            raise ValueError("A token is required for this authentication type.")
    if data["clear_token"]:
        data["has_token"] = False

    if data["interval_seconds"] < 10:
        raise ValueError("Interval must be at least 10 seconds.")
    if data["timeout_seconds"] < 1 or data["timeout_seconds"] >= data["interval_seconds"]:
        raise ValueError("Timeout must be at least 1 second and shorter than the interval.")
    if data["offset_seconds"] < 0 or data["offset_seconds"] >= data["interval_seconds"]:
        raise ValueError("Offset must be between 0 and interval-1 seconds.")
    if not 1 <= data["failure_threshold"] <= 100:
        raise ValueError("Failure threshold must be between 1 and 100.")
    if not 1 <= data["recovery_threshold"] <= 100:
        raise ValueError("Recovery threshold must be between 1 and 100.")
    if not 0 <= data["stale_threshold"] <= 10000:
        raise ValueError("Stale threshold must be between 0 and 10000.")
    if data["fallback_mode"] not in FALLBACK_MODES:
        raise ValueError("Unknown fallback mode.")
    if bool(data["active_from"]) != bool(data["active_until"]):
        raise ValueError("Set both active-from and active-until, or neither.")
    if data["active_from"]:
        if (
            timeslots.parse_hhmm(data["active_from"]) is None
            or timeslots.parse_hhmm(data["active_until"]) is None
        ):
            raise ValueError("Active hours must use HH:MM.")

    try:
        headers = json.loads(data["extra_headers"] or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"Extra headers must be valid JSON: {exc}") from exc
    if not isinstance(headers, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in headers.items()
    ):
        raise ValueError("Extra headers must be a JSON object with string values.")
    data["extra_headers_obj"] = headers

    settings = get_settings()
    camera_stub = SimpleNamespace(
        name=data["name"], local_filename_template=data["local_filename_template"]
    )
    try:
        timeslots.render_local_relative(camera_stub, utcnow(), settings.zone)
    except ValueError as exc:
        raise ValueError(f"Local filename template: {exc}") from exc

    destinations = {destination.id: destination for destination in _all_destinations(db)}
    for destination_id, item in data["links"].items():
        if not item["enabled"]:
            continue
        destination = destinations.get(destination_id)
        if destination is None:
            raise ValueError("Unknown destination in link list.")
        if not item["archive_filename_template"] and not item["latest_filename"]:
            raise ValueError(
                f"Destination '{destination.name}' needs an archive filename, "
                "a latest filename, or both."
            )
        link_stub = SimpleNamespace(
            remote_dir_template=item["remote_dir_template"],
            archive_filename_template=item["archive_filename_template"] or None,
            latest_filename=item["latest_filename"] or None,
        )
        try:
            timeslots.archive_path_for(destination, link_stub, camera_stub, utcnow(), settings.zone)
            timeslots.latest_path_for(destination, link_stub, camera_stub, utcnow(), settings.zone)
        except ValueError as exc:
            raise ValueError(f"Destination '{destination.name}': {exc}") from exc
    return data, destinations


def _apply(camera: Camera, data: dict, db: Session, destinations: dict[int, Destination]) -> None:
    camera.name = data["name"]
    camera.url = data["url"]
    camera.auth_type = data["auth_type"]
    camera.username = data["username"] or None
    camera.auth_param_name = data["auth_param_name"] or None
    camera.extra_headers = data["extra_headers_obj"]
    camera.verify_tls = data["verify_tls"]
    camera.timeout_seconds = data["timeout_seconds"]
    camera.interval_seconds = data["interval_seconds"]
    camera.offset_seconds = data["offset_seconds"]
    camera.active_from = data["active_from"] or None
    camera.active_until = data["active_until"] or None
    camera.enabled = data["enabled"]
    camera.muted = data["muted"]
    camera.failure_threshold = data["failure_threshold"]
    camera.recovery_threshold = data["recovery_threshold"]
    camera.stale_threshold = data["stale_threshold"]
    camera.local_filename_template = data["local_filename_template"]
    camera.fallback_mode = data["fallback_mode"]
    camera.keep_local_after_upload = data["keep_local_after_upload"]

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


async def _apply_fallback_upload(form, camera: Camera, db: Session) -> None:
    settings = get_settings()
    upload = form.get("fallback_image")
    if upload is not None and getattr(upload, "filename", ""):
        raw = await upload.read()
        if len(raw) > 10 * 1024 * 1024:
            raise ValueError("Fallback image must be smaller than 10 MB.")
        prepared = prepare_image(raw)
        camera.fallback_image = storage.save_fallback_image(settings, camera.id, prepared.data)
    elif form_bool(form, "clear_fallback"):
        storage.delete_fallback_image(settings, camera.id)
        camera.fallback_image = None


@router.get("/cameras", response_class=HTMLResponse, name="cameras")
async def cameras_view(request: Request, db: Session = Depends(get_db)):
    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    return render(
        request,
        "cameras.html",
        cameras=cameras,
        latest={camera.id: latest_snapshot(db, camera.id) for camera in cameras},
        next_runs={camera.id: next_run_for(camera.id) for camera in cameras},
    )


@router.get("/cameras/new", response_class=HTMLResponse, name="camera_new")
async def camera_new(request: Request, db: Session = Depends(get_db)):
    destinations = _all_destinations(db)
    return render(
        request,
        "camera_form.html",
        form=_form_new(destinations),
        destinations=destinations,
        camera=None,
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
        camera = Camera()
        _apply(camera, data, db, destination_map)
        db.add(camera)
        db.flush()
        await _apply_fallback_upload(form, camera, db)
        db.commit()
        reschedule_camera(camera.id)
        flash(request, f"Camera '{camera.name}' created.")
        return redirect_to(request, "/cameras")
    except ValueError as exc:
        return render(
            request,
            "camera_form.html",
            form=data,
            destinations=destinations,
            camera=None,
            error=str(exc),
            status_code=400,
        )


@router.get("/cameras/{camera_id}/edit", response_class=HTMLResponse, name="camera_edit")
async def camera_edit(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    return render(
        request,
        "camera_form.html",
        form=_form_from_camera(camera, _all_destinations(db)),
        destinations=_all_destinations(db),
        camera=camera,
        latest=latest_snapshot(db, camera.id),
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
        _apply(camera, data, db, destination_map)
        await _apply_fallback_upload(form, camera, db)
        db.commit()
        reschedule_camera(camera.id)
        flash(request, f"Camera '{camera.name}' updated.")
        return redirect_to(request, "/cameras")
    except ValueError as exc:
        return render(
            request,
            "camera_form.html",
            form=data,
            destinations=destinations,
            camera=camera,
            error=str(exc),
            status_code=400,
        )


@router.post("/cameras/{camera_id}/delete", name="camera_delete")
async def camera_delete(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    name = camera.name
    settings = get_settings()
    paths = storage.camera_file_paths(db, camera)
    unschedule_camera(camera.id)
    db.delete(camera)
    db.commit()
    for relative in paths:
        storage.delete_local_file(settings, relative)
    storage.delete_fallback_image(settings, camera.id)
    flash(request, f"Camera '{name}' deleted.", "warn")
    return redirect_to(request, "/cameras")


@router.post("/cameras/{camera_id}/test", name="camera_test")
async def camera_test(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    spawn_capture(camera.id, trigger="manual")
    flash(request, f"Capture for '{camera.name}' started. Reload in a moment to see the preview.")
    return redirect_to(request, safe_next(str(form.get("next", "")) or None))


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


@router.get("/cameras/{camera_id}/latest.jpg", name="camera_latest")
async def camera_latest(camera_id: int, db: Session = Depends(get_db)):
    settings = get_settings()
    snapshot = latest_snapshot(db, camera_id)
    if snapshot is None:
        raise HTTPException(404, "No snapshot available")
    path = storage.local_file_path(settings, snapshot.local_path)
    if path is None or not path.exists():
        raise HTTPException(404, "Snapshot file is unavailable")
    return FileResponse(path, media_type="image/jpeg")
