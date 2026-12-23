# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import storage
from ..camera import fetch_snapshot
from ..capture import image_limit
from ..config import get_settings
from ..db import get_db
from ..i18n import t
from ..imaging import PreparedImage, prepare_image
from ..models import Camera, CameraDestination, CameraVariant, Snapshot
from ..scheduler import (
    reschedule_camera,
    spawn_capture,
    unschedule_camera,
)
from ..stats import latest_snapshot
from ..util import redact_text
from .camera_form import (
    all_destinations,
    apply_form,
    form_from_camera,
    form_from_request,
    new_form,
    preview_runtime,
    render_link_previews,
    validate_form,
)
from .common import (
    FieldError,
    confirmation_page,
    flash,
    form_bool,
    placeholder_response,
    redirect_to,
    render,
    safe_next,
    verify_csrf,
)

router = APIRouter()
log = logging.getLogger(__name__)

MAX_FALLBACK_BYTES = 10 * 1024 * 1024


async def read_fallback_upload(form) -> PreparedImage | None:
    """Read and decode an uploaded placeholder image.

    This runs before the database write. File I/O during an open write transaction keeps the SQLite
    lock and stops captures.
    """
    upload = form.get("fallback_image")
    if upload is None or not getattr(upload, "filename", ""):
        return None
    raw = await upload.read(MAX_FALLBACK_BYTES + 1)
    if len(raw) > MAX_FALLBACK_BYTES:
        raise FieldError(t("The placeholder image must be smaller than 10 MB."), "fallback_image")
    try:
        async with image_limit():
            return await asyncio.to_thread(prepare_image, raw)
    except ValueError as exc:
        raise FieldError(t("Placeholder image: {error}", error=exc), "fallback_image") from exc


def _apply_fallback_upload(form, camera: Camera, prepared: PreparedImage | None) -> None:
    settings = get_settings()
    if prepared is not None:
        camera.fallback_image = storage.save_fallback_image(settings, camera.id, prepared.data)
    elif form_bool(form, "clear_fallback"):
        storage.delete_fallback_image(settings, camera.id)
        camera.fallback_image = None


@router.post("/cameras/link-preview", name="camera_link_preview")
async def camera_link_preview(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destinations = {destination.id: destination for destination in all_destinations(db)}
    camera = None
    raw_id = str(form.get("camera_id", "")).strip()
    if raw_id:
        try:
            camera = db.get(Camera, int(raw_id))
        except ValueError:
            camera = None
    current = (
        form_from_camera(camera, list(destinations.values()))
        if camera is not None
        else new_form(list(destinations.values()))
    )
    try:
        data = form_from_request(form, list(destinations.values()), current)
        previews = render_link_previews(data, destinations, get_settings())
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        log.exception("could not render camera link preview")
        return JSONResponse(
            {"error": t("Could not render preview paths. Check the patterns.")},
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
        runtime = preview_runtime(db, form)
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
    destinations = all_destinations(db)
    form_data = new_form(destinations)
    return render(
        request,
        "camera_form.html",
        form=form_data,
        destinations=destinations,
        camera=None,
        link_previews=render_link_previews(
            form_data, {destination.id: destination for destination in destinations}, get_settings()
        ),
    )


@router.post("/cameras/new", response_class=HTMLResponse, name="camera_create")
async def camera_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destinations = all_destinations(db)
    data = new_form(destinations)
    try:
        data = form_from_request(form, destinations, data)
        data, destination_map = validate_form(db, data, None)
        fallback = await read_fallback_upload(form)
        camera = Camera()
        apply_form(camera, data, db, destination_map)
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
            t(
                "Camera '{name}' is created. The first capture is in progress. Its image shows "
                "below.",
                name=camera.name,
            )
            if first_capture
            else t("Camera '{name}' is created.", name=camera.name),
        )
        _warn_root_paths(request, data)
        return redirect_to(request, f"/cameras/{camera.id}/edit")
    except ValueError as exc:
        db.rollback()
        return _render_form_error(request, db, data, destinations, None, exc)


def _warn_root_paths(request: Request, data: dict) -> None:
    """A set that requests only '/' usually has no image path."""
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
            t(
                "Parameter set {value} uses the root path '/' of the camera. Most cameras give "
                "images on a different path. Click “Test” to make sure.",
                value=", ".join(repr(name) for name in names),
            ),
            "warn",
        )


@router.get("/cameras/{camera_id}/edit", response_class=HTMLResponse, name="camera_edit")
async def camera_edit(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, t("Camera not found"))
    destinations = all_destinations(db)
    form_data = form_from_camera(camera, destinations)
    return render(
        request,
        "camera_form.html",
        form=form_data,
        destinations=destinations,
        camera=camera,
        latest=latest_snapshot(db, camera.id),
        link_previews=render_link_previews(
            form_data, {destination.id: destination for destination in destinations}, get_settings()
        ),
    )


@router.post("/cameras/{camera_id}/edit", response_class=HTMLResponse, name="camera_update")
async def camera_update(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, t("Camera not found"))
    form = await request.form()
    verify_csrf(request, form)
    destinations = all_destinations(db)
    current = form_from_camera(camera, destinations)
    data = current
    try:
        data = form_from_request(form, destinations, current)
        data, destination_map = validate_form(db, data, camera_id)
        fallback = await read_fallback_upload(form)
        apply_form(camera, data, db, destination_map)
        _apply_fallback_upload(form, camera, fallback)
        db.commit()
        reschedule_camera(camera.id)
        flash(request, t("Camera '{name}' is saved.", name=camera.name))
        _warn_root_paths(request, data)
        return redirect_to(request, "/cameras")
    except ValueError as exc:
        db.rollback()
        camera = db.get(Camera, camera_id)
        return _render_form_error(request, db, data, destinations, camera, exc)


def _render_form_error(
    request: Request, db: Session, data: dict, destinations, camera, exc: ValueError
):
    field = exc.field if isinstance(exc, FieldError) else None
    message = str(exc)
    # Do not show a password that was typed into the address.
    data["url_host"] = data["url_host"].rpartition("@")[2]
    if data.get("password") or data.get("token"):
        message += " " + t("Secret fields and file uploads are not kept: enter them again.")
    return render(
        request,
        "camera_form.html",
        form=data,
        destinations=destinations,
        camera=camera,
        latest=latest_snapshot(db, camera.id) if camera is not None else None,
        link_previews=render_link_previews(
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
        raise HTTPException(404, t("Camera not found"))
    confirm = confirmation_page(
        request,
        form,
        title=t("Delete camera '{name}'?", name=camera.name),
        message=t(
            "The server deletes the camera, its parameter sets, its local images "
            "and its images in the queue."
        ),
        button=t("Delete camera"),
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
    flash(request, t("Camera '{name}' is deleted.", name=name), "warn")
    return redirect_to(request, "/cameras")


@router.post("/cameras/{camera_id}/sets/{set_id}/delete", name="camera_set_delete")
async def camera_set_delete(
    camera_id: int, set_id: int, request: Request, db: Session = Depends(get_db)
):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    variant = db.get(CameraVariant, set_id)
    if camera is None or variant is None or variant.camera_id != camera.id:
        raise HTTPException(404, t("Parameter set not found"))
    back = f"/cameras/{camera.id}/edit"
    others = [item for item in camera.variants if item.id != variant.id]
    if not any(item.enabled for item in others):
        flash(request, t("A camera needs one active parameter set. Activate another one."), "error")
        return redirect_to(request, back)
    confirm = confirmation_page(
        request,
        form,
        title=t("Delete parameter set '{name}'?", name=variant.name),
        message=t(
            "The server deletes the settings of this set. Its saved images and its images in the "
            "queue stay."
        ),
        button=t("Delete parameter set"),
        cancel=back,
    )
    if confirm is not None:
        return confirm
    name = variant.name
    # The database clears the references in snapshots and links (ON DELETE SET NULL). The ORM
    # would load all snapshots of the set for this.
    db.execute(delete(CameraVariant).where(CameraVariant.id == set_id))
    db.expire_all()
    _mirror_primary_set(camera)
    db.commit()
    reschedule_camera(camera.id)
    flash(request, t("Parameter set '{name}' is deleted.", name=name))
    return redirect_to(request, back)


def _mirror_primary_set(camera: Camera) -> None:
    """The fields of the camera repeat the first active set (AGENTS.md)."""
    primary = camera.primary_variant
    if primary is None:
        return
    camera.url = primary.url
    camera.interval_seconds = primary.interval_seconds
    camera.offset_seconds = primary.offset_seconds
    camera.random_offset_seconds = primary.random_offset_seconds
    camera.active_from = primary.active_from
    camera.active_until = primary.active_until


@router.post("/cameras/{camera_id}/test", name="camera_test")
async def camera_test(camera_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(404, t("Camera not found"))
    count = _start_capture(camera)
    next_path = safe_next(str(form.get("next", "")) or f"/cameras/{camera.id}/edit")
    if count > 1:
        message = t(
            "The capture for '{name}' started ({count} parameter sets). Wait some seconds. "
            "Then load the page again to see the new images.",
            name=camera.name,
            count=count,
        )
    else:
        message = t(
            "The capture for '{name}' started. Wait some seconds. Then load the page "
            "again to see the new image.",
            name=camera.name,
        )
    flash(request, message)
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
        raise HTTPException(404, t("Camera not found"))
    name = _unique_name(db, t("{name} copy", name=original.name))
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
    copies: dict[int, CameraVariant] = {}
    if original.variants:
        for variant in original.variants:
            copies[variant.id] = CameraVariant(
                camera=clone,
                name=variant.name,
                url=variant.url,
                interval_seconds=variant.interval_seconds,
                offset_seconds=variant.offset_seconds,
                random_offset_seconds=variant.random_offset_seconds,
                active_from=variant.active_from,
                active_until=variant.active_until,
                archive_filename_template=variant.archive_filename_template,
                latest_filename=variant.latest_filename,
                enabled=variant.enabled,
            )
            db.add(copies[variant.id])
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
                message_variant=copies.get(link.message_variant_id or -1),
            )
        )
    db.commit()
    flash(request, t("The copy of the camera is '{name}'. It is not active.", name=clone.name))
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
        raise HTTPException(404, t("Camera not found"))
    name, fallback = camera.name, camera.fallback_image
    db.close()
    return await placeholder_response(name, fallback)


@router.get("/cameras/{camera_id}/latest.jpg", name="camera_latest")
async def camera_latest(camera_id: int, db: Session = Depends(get_db)):
    settings = get_settings()
    snapshot = latest_snapshot(db, camera_id)
    if snapshot is None:
        raise HTTPException(404, t("No image is available"))
    # The preview copy stays after the upload cleanup. Older installations use the local file.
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
        raise HTTPException(404, t("The image file is not available"))
    return FileResponse(path, media_type="image/jpeg")
