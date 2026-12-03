from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..imaging import make_placeholder
from ..models import Camera, Destination, Snapshot, Transfer
from ..timeslots import localize
from ..transfers import queue
from ..transfers.protocols import runtime_from_destination, test_remote
from ..transfers.worker import sync_destination, wake_destinations
from ..util import utcnow
from .common import (
    flash,
    form_bool,
    form_int,
    form_minutes,
    form_text,
    redirect_to,
    render,
    verify_csrf,
)

router = APIRouter()

PROTOCOLS = {"ftps", "sftp", "scp"}
UPLOAD_MODES = {"immediate", "interval"}


def _default_port(protocol: str, ftps_mode: str) -> int:
    if protocol == "ftps":
        return 990 if ftps_mode == "implicit" else 21
    return 22


def _form_new() -> dict:
    return {
        "id": None,
        "name": "",
        "protocol": "ftps",
        "ftps_mode": "explicit",
        "host": "",
        "port": 21,
        "username": "",
        "auth_type": "password",
        "password": "",
        "private_key": "",
        "key_passphrase": "",
        "base_dir": "/",
        "passive": True,
        "verify_tls": True,
        "strict_host_key": True,
        "atomic_upload": True,
        "upload_mode": "immediate",
        "upload_interval_seconds": 300,
        "max_batch_size": 50,
        "max_attempts": 10,
        "max_age_hours": 24,
        "failure_threshold": 2,
        "enabled": True,
        "has_password": False,
        "has_private_key": False,
        "clear_password": False,
        "clear_key": False,
        "host_key_fingerprint": None,
    }


def _form_from_destination(destination: Destination) -> dict:
    return {
        "id": destination.id,
        "name": destination.name,
        "protocol": destination.protocol,
        "ftps_mode": destination.ftps_mode,
        "host": destination.host,
        "port": destination.port,
        "username": destination.username,
        "auth_type": destination.auth_type,
        "password": "",
        "private_key": "",
        "key_passphrase": "",
        "base_dir": destination.base_dir,
        "passive": destination.passive,
        "verify_tls": destination.verify_tls,
        "strict_host_key": destination.strict_host_key,
        "atomic_upload": destination.atomic_upload,
        "upload_mode": destination.upload_mode,
        "upload_interval_seconds": destination.upload_interval_seconds,
        "max_batch_size": destination.max_batch_size,
        "max_attempts": destination.max_attempts,
        "max_age_hours": destination.max_age_hours,
        "failure_threshold": destination.failure_threshold,
        "enabled": destination.enabled,
        "has_password": bool(destination.password_enc),
        "has_private_key": bool(destination.private_key_enc),
        "clear_password": False,
        "clear_key": False,
        "host_key_fingerprint": destination.host_key_fingerprint,
    }


def _form_from_request(form, current: dict) -> dict:
    return {
        "id": current.get("id"),
        "name": form_text(form, "name"),
        "protocol": form_text(form, "protocol", "ftps"),
        "ftps_mode": form_text(form, "ftps_mode", "explicit"),
        "host": form_text(form, "host"),
        "port": form_int(
            form,
            "port",
            _default_port(
                form_text(form, "protocol", "ftps"), form_text(form, "ftps_mode", "explicit")
            ),
        ),
        "username": form_text(form, "username"),
        "auth_type": form_text(form, "auth_type", "password"),
        "password": str(form.get("password", "")),
        "private_key": str(form.get("private_key", "")),
        "key_passphrase": str(form.get("key_passphrase", "")),
        "base_dir": form_text(form, "base_dir", "/"),
        "passive": form_bool(form, "passive"),
        "verify_tls": form_bool(form, "verify_tls"),
        "strict_host_key": form_bool(form, "strict_host_key"),
        "atomic_upload": form_bool(form, "atomic_upload"),
        "upload_mode": form_text(form, "upload_mode", "immediate"),
        "upload_interval_seconds": form_minutes(
            form, "upload_interval_minutes", 300, "upload_interval_seconds"
        ),
        "max_batch_size": form_int(form, "max_batch_size", 50),
        "max_attempts": form_int(form, "max_attempts", 10),
        "max_age_hours": form_int(form, "max_age_hours", 24),
        "failure_threshold": form_int(form, "failure_threshold", 2),
        "enabled": form_bool(form, "enabled"),
        "has_password": current.get("has_password", False)
        and not form_bool(form, "clear_password"),
        "has_private_key": current.get("has_private_key", False)
        and not form_bool(form, "clear_key"),
        "clear_password": form_bool(form, "clear_password"),
        "clear_key": form_bool(form, "clear_key"),
        "host_key_fingerprint": current.get("host_key_fingerprint"),
    }


def _validate(db: Session, data: dict, destination_id: int | None) -> None:
    if not data["name"]:
        raise ValueError("Name is required.")
    clash = db.scalar(
        select(Destination).where(
            Destination.name == data["name"],
            Destination.id != (destination_id or -1),
        )
    )
    if clash is not None:
        raise ValueError("A destination with this name already exists.")
    if data["protocol"] not in PROTOCOLS:
        raise ValueError("Unknown protocol.")
    if data["protocol"] == "ftps" and data["ftps_mode"] not in {"explicit", "implicit"}:
        raise ValueError("Unknown FTPS mode.")
    if not data["host"]:
        raise ValueError("Host is required.")
    if not 1 <= data["port"] <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    if data["auth_type"] not in {"password", "key"}:
        raise ValueError("Unknown authentication type.")
    if data["protocol"] == "ftps" and data["auth_type"] != "password":
        raise ValueError("FTPS supports password authentication only.")
    if data["protocol"] in {"sftp", "scp"} and data["auth_type"] == "key":
        if not data["private_key"] and not data["has_private_key"]:
            raise ValueError("A private key is required for key authentication.")
    if not data["base_dir"].startswith("/"):
        raise ValueError("Base directory must be an absolute remote path.")
    if ".." in data["base_dir"].replace("\\", "/").split("/"):
        raise ValueError("Base directory must not contain '..'.")
    if data["upload_mode"] not in UPLOAD_MODES:
        raise ValueError("Unknown upload mode.")
    if data["upload_mode"] == "interval" and data["upload_interval_seconds"] < 10:
        raise ValueError("Upload interval must be at least 0.17 minutes (10 seconds).")
    if not 1 <= data["max_batch_size"] <= 500:
        raise ValueError("Batch size must be between 1 and 500.")
    if not 1 <= data["max_attempts"] <= 100:
        raise ValueError("Max attempts must be between 1 and 100.")
    if not 0 <= data["max_age_hours"] <= 8760:
        raise ValueError("Max age must be between 0 and 8760 hours.")
    if not 1 <= data["failure_threshold"] <= 100:
        raise ValueError("Failure threshold must be between 1 and 100.")


def _apply(destination: Destination, data: dict) -> None:
    settings = get_settings()
    destination.name = data["name"]
    destination.protocol = data["protocol"]
    destination.ftps_mode = data["ftps_mode"]
    destination.host = data["host"]
    destination.port = data["port"]
    destination.username = data["username"]
    destination.auth_type = data["auth_type"]
    destination.base_dir = data["base_dir"]
    destination.passive = data["passive"]
    destination.verify_tls = data["verify_tls"]
    destination.strict_host_key = data["strict_host_key"]
    destination.atomic_upload = data["atomic_upload"]
    destination.upload_mode = data["upload_mode"]
    destination.upload_interval_seconds = data["upload_interval_seconds"]
    destination.max_batch_size = data["max_batch_size"]
    destination.max_attempts = data["max_attempts"]
    destination.max_age_hours = data["max_age_hours"]
    destination.failure_threshold = data["failure_threshold"]
    destination.enabled = data["enabled"]

    if data["password"]:
        destination.password_enc = encrypt(settings, data["password"])
    elif data["clear_password"]:
        destination.password_enc = None
    if data["private_key"]:
        destination.private_key_enc = encrypt(settings, data["private_key"])
        destination.key_passphrase_enc = (
            encrypt(settings, data["key_passphrase"]) if data["key_passphrase"] else None
        )
    elif data["clear_key"]:
        destination.private_key_enc = None
        destination.key_passphrase_enc = None
    elif data["key_passphrase"]:
        destination.key_passphrase_enc = encrypt(settings, data["key_passphrase"])


def _recent_transfers(db: Session, destination_id: int, limit: int = 20):
    return db.execute(
        select(Transfer, Snapshot, Camera)
        .join(Snapshot, Transfer.snapshot_id == Snapshot.id)
        .join(Camera, Snapshot.camera_id == Camera.id)
        .where(Transfer.destination_id == destination_id)
        .order_by(Transfer.created_at.desc())
        .limit(limit)
    ).all()


async def _run_destination_test(destination: Destination, db: Session) -> str:
    settings = get_settings()
    runtime = runtime_from_destination(destination, settings)
    payload = make_placeholder("connection test", localize(utcnow(), settings.zone))
    fingerprint = await asyncio.to_thread(test_remote, runtime, payload)
    if fingerprint and fingerprint != destination.host_key_fingerprint:
        destination.host_key_fingerprint = fingerprint
        db.commit()
    extra = f" Pinned host key: {fingerprint}." if fingerprint else ""
    return f"Connection to '{destination.name}' succeeded.{extra}"


@router.get("/destinations", response_class=HTMLResponse, name="destinations")
async def destinations_view(request: Request, db: Session = Depends(get_db)):
    destinations = db.scalars(select(Destination).order_by(Destination.name)).all()
    return render(request, "destinations.html", destinations=destinations)


@router.get("/destinations/new", response_class=HTMLResponse, name="destination_new")
async def destination_new(request: Request):
    return render(request, "destination_form.html", form=_form_new(), destination=None)


@router.post("/destinations/new", response_class=HTMLResponse, name="destination_create")
async def destination_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    data = _form_new()
    try:
        data = _form_from_request(form, data)
        _validate(db, data, None)
        destination = Destination()
        db.add(destination)
        _apply(destination, data)
        db.commit()
        sync_destination(destination.id, destination.enabled)
        flash(request, f"Destination '{destination.name}' created.")
        if form.get("save_and_test") is not None:
            try:
                flash(request, await _run_destination_test(destination, db))
            except Exception as exc:
                flash(request, f"Connection test failed: {exc}", "error")
            return redirect_to(request, f"/destinations/{destination.id}/edit")
        return redirect_to(request, "/destinations")
    except ValueError as exc:
        return render(
            request,
            "destination_form.html",
            form=data,
            destination=None,
            error=str(exc),
            status_code=400,
        )


@router.get(
    "/destinations/{destination_id}/edit", response_class=HTMLResponse, name="destination_edit"
)
async def destination_edit(destination_id: int, request: Request, db: Session = Depends(get_db)):
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    return render(
        request,
        "destination_form.html",
        form=_form_from_destination(destination),
        destination=destination,
        transfers=_recent_transfers(db, destination.id),
    )


@router.post(
    "/destinations/{destination_id}/edit", response_class=HTMLResponse, name="destination_update"
)
async def destination_update(destination_id: int, request: Request, db: Session = Depends(get_db)):
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    form = await request.form()
    verify_csrf(request, form)
    current = _form_from_destination(destination)
    data = current
    try:
        data = _form_from_request(form, current)
        _validate(db, data, destination_id)
        _apply(destination, data)
        db.commit()
        sync_destination(destination.id, destination.enabled)
        flash(request, f"Destination '{destination.name}' updated.")
        if form.get("save_and_test") is not None:
            try:
                flash(request, await _run_destination_test(destination, db))
            except Exception as exc:
                flash(request, f"Connection test failed: {exc}", "error")
            return redirect_to(request, f"/destinations/{destination.id}/edit")
        return redirect_to(request, "/destinations")
    except ValueError as exc:
        return render(
            request,
            "destination_form.html",
            form=data,
            destination=destination,
            transfers=_recent_transfers(db, destination.id),
            error=str(exc),
            status_code=400,
        )


@router.post("/destinations/{destination_id}/delete", name="destination_delete")
async def destination_delete(destination_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    name = destination.name
    sync_destination(destination.id, False)
    db.delete(destination)
    db.commit()
    flash(request, f"Destination '{name}' deleted.", "warn")
    return redirect_to(request, "/destinations")


@router.post("/destinations/{destination_id}/test", name="destination_test")
async def destination_test(destination_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    try:
        flash(request, await _run_destination_test(destination, db))
    except Exception as exc:
        flash(request, f"Connection test failed: {exc}", "error")
    return redirect_to(request, f"/destinations/{destination.id}/edit")


@router.post("/destinations/{destination_id}/reset-host-key", name="destination_reset_host_key")
async def destination_reset_host_key(
    destination_id: int, request: Request, db: Session = Depends(get_db)
):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    destination.host_key_fingerprint = None
    db.commit()
    flash(request, "Pinned SSH host key cleared. The next connection will pin a new key.", "warn")
    return redirect_to(request, f"/destinations/{destination.id}/edit")


@router.post("/destinations/{destination_id}/retry-failed", name="destination_retry_failed")
async def destination_retry_failed(
    destination_id: int, request: Request, db: Session = Depends(get_db)
):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, "Destination not found")
    count = queue.retry_failed_for_destination(db, destination.id)
    db.commit()
    wake_destinations({destination.id}, force=True)
    flash(request, f"Re-queued {count} failed transfer(s).")
    return redirect_to(request, f"/destinations/{destination.id}/edit")
