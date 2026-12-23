# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from itertools import pairwise

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..i18n import t
from ..imaging import make_placeholder
from ..models import Camera, CameraDestination, Destination, Snapshot, Transfer
from ..notify import load_config, split_list
from ..timeslots import localize, next_cron_runs, parse_cron
from ..transfers import queue
from ..transfers.messaging import MESSAGE_PROTOCOLS, invalid_recipients
from ..transfers.protocols import runtime_from_destination, test_remote
from ..transfers.worker import sync_destination, wake_destinations
from ..util import utcnow
from .common import (
    FieldError,
    confirmation_page,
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

FILE_PROTOCOLS = {"ftps", "sftp", "scp"}
PROTOCOLS = FILE_PROTOCOLS | MESSAGE_PROTOCOLS
UPLOAD_MODES = {"immediate", "interval", "schedule"}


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
        "recipients": "",
        "upload_mode": "immediate",
        "upload_interval_seconds": 300,
        "upload_schedule": "",
        "message_image": "latest",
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
        "recipients": destination.recipients or "",
        "upload_mode": destination.upload_mode,
        "upload_interval_seconds": destination.upload_interval_seconds,
        "upload_schedule": destination.upload_schedule or "",
        "message_image": destination.message_image,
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
        # The GUI does not show this field. If it is not in the form, keep the saved value.
        "passive": form_bool(form, "passive")
        if "passive" in form
        else current.get("passive", True),
        "verify_tls": form_bool(form, "verify_tls"),
        "strict_host_key": form_bool(form, "strict_host_key"),
        "atomic_upload": form_bool(form, "atomic_upload"),
        "recipients": ", ".join(
            split_list(str(form.get("recipients_" + form_text(form, "protocol", "ftps"), "")))
        ),
        "upload_mode": form_text(form, "upload_mode", "immediate"),
        "upload_interval_seconds": form_minutes(
            form, "upload_interval_minutes", 300, "upload_interval_seconds"
        ),
        "upload_schedule": " ".join(form_text(form, "upload_schedule").split()),
        "message_image": form_text(form, "message_image", current.get("message_image", "latest")),
        "max_batch_size": form_int(form, "max_batch_size", int(current.get("max_batch_size", 50))),
        "max_attempts": form_int(form, "max_attempts", int(current.get("max_attempts", 10))),
        "max_age_hours": form_int(form, "max_age_hours", int(current.get("max_age_hours", 24))),
        "failure_threshold": form_int(
            form, "failure_threshold", int(current.get("failure_threshold", 2))
        ),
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
        raise FieldError(t("Type a name."), "name")
    clash = db.scalar(
        select(Destination).where(
            Destination.name == data["name"],
            Destination.id != (destination_id or -1),
        )
    )
    if clash is not None:
        raise FieldError(t("A destination with this name exists. Type a different name."), "name")
    if data["protocol"] not in PROTOCOLS:
        raise FieldError(t("Select a type from the list."), "protocol")
    if data["protocol"] in MESSAGE_PROTOCOLS:
        _validate_message(db, data)
    else:
        _validate_file_server(db, data, destination_id)
    if data["message_image"] not in queue.MESSAGE_IMAGES:
        raise FieldError(t("Select an image from the list."), "message_image")
    if data["upload_mode"] not in UPLOAD_MODES:
        raise FieldError(t("Select a send time from the list."), "upload_mode")
    if data["upload_mode"] == "interval" and data["upload_interval_seconds"] < 10:
        raise FieldError(
            t("The interval must be 0.17 minutes (10 seconds) or more."),
            "upload_interval_minutes",
        )
    if data["upload_mode"] == "schedule":
        try:
            parse_cron(data["upload_schedule"], get_settings().zone)
        except ValueError as exc:
            raise FieldError(
                t(
                    "Schedule: {exc}. Use five fields: minute hour day month weekday. Example: "
                    "0 8,12,18 * * *.",
                    exc=exc,
                ),
                "upload_schedule",
            ) from exc
    if not 1 <= data["max_batch_size"] <= 500:
        raise FieldError(t("The batch size must be 1 to 500."), "max_batch_size")
    if not 1 <= data["max_attempts"] <= 100:
        raise FieldError(t("Attempts per file must be 1 to 100."), "max_attempts")
    if not 0 <= data["max_age_hours"] <= 8760:
        raise FieldError(t("Give up after must be 0 to 8760 hours."), "max_age_hours")
    if not 1 <= data["failure_threshold"] <= 100:
        raise FieldError(t("The failure threshold must be 1 to 100."), "failure_threshold")


def _message_defaults(db: Session) -> dict:
    """The default recipients of email and Telegram destinations (the form shows them)."""
    config = load_config(db, get_settings())
    return {
        "email": ", ".join(config.smtp_to),
        "telegram": ", ".join(config.telegram_chat_ids),
        "smtp_ready": bool(config.smtp_host),
        "telegram_ready": bool(config.telegram_token),
    }


def _validate_message(db: Session, data: dict) -> None:
    recipients = split_list(data["recipients"])
    bad = invalid_recipients(data["protocol"], recipients)
    if bad:
        value = ", ".join(bad[:3])
        message = (
            t("This is not a correct email address: {value}", value=value)
            if data["protocol"] == "email"
            else t("This is not a correct chat ID: {value}", value=value)
        )
        raise FieldError(
            message,
            "recipients_" + data["protocol"],
        )
    defaults = _message_defaults(db)
    if data["protocol"] == "email":
        if not defaults["smtp_ready"]:
            raise FieldError(t("First, set up the mail server in Settings."), "protocol")
        if not recipients and not defaults["email"]:
            raise FieldError(t("Type one or more recipients."), "recipients_email")
    else:
        if not defaults["telegram_ready"]:
            raise FieldError(t("First, set up the Telegram bot in Settings."), "protocol")
        if not recipients and not defaults["telegram"]:
            raise FieldError(t("Type one or more chat IDs."), "recipients_telegram")


def _validate_file_server(db: Session, data: dict, destination_id: int | None) -> None:
    if data["protocol"] == "ftps" and data["ftps_mode"] not in {"explicit", "implicit"}:
        raise FieldError(t("Select an encryption from the list."), "ftps_mode")
    if not data["host"]:
        raise FieldError(t("Type a host."), "host")
    if not 1 <= data["port"] <= 65535:
        raise FieldError(t("The port must be 1 to 65535."), "port")
    if data["auth_type"] not in {"password", "key"}:
        raise FieldError(t("Select an authentication from the list."), "auth_type")
    if data["protocol"] == "ftps" and data["auth_type"] != "password":
        raise FieldError(t("FTPS uses only password authentication."), "auth_type")
    if data["protocol"] in {"sftp", "scp"} and data["auth_type"] == "key":
        if not data["private_key"] and not data["has_private_key"]:
            raise FieldError(t("Paste a private key. Key authentication needs it."), "private_key")
    if not data["base_dir"].startswith("/"):
        raise FieldError(t("The remote folder must start with /."), "base_dir")
    if ".." in data["base_dir"].replace("\\", "/").split("/"):
        raise FieldError(t("The remote folder must not contain '..'."), "base_dir")
    _check_secret_target(db, data, destination_id)


def _check_secret_target(db: Session, data: dict, destination_id: int | None) -> None:
    """Saved credentials must not follow a changed server.

    Else a (stolen) session can set the destination to a different host. That host then gets the
    saved password or key at the next upload or test.
    """
    if destination_id is None:
        return
    destination = db.get(Destination, destination_id)
    if destination is None:
        return
    before = _endpoint(destination.protocol, destination.host, destination.port)
    if before == _endpoint(data["protocol"], data["host"], data["port"]):
        return
    if (
        data["auth_type"] == "password"
        and destination.password_enc
        and not data["password"]
        and not data["clear_password"]
    ):
        raise FieldError(
            t(
                "The server, the port or the type changed. Type the password again, "
                "or remove the saved password."
            ),
            "password",
        )
    if (
        data["auth_type"] == "key"
        and destination.private_key_enc
        and not data["private_key"]
        and not data["clear_key"]
    ):
        raise FieldError(
            t(
                "The server, the port or the type changed. Paste the private key again, "
                "or remove the saved key."
            ),
            "private_key",
        )


def _endpoint(protocol: str, host: str, port: int) -> tuple[str, str, int]:
    return protocol, host.strip().lower(), int(port)


def _apply(destination: Destination, data: dict) -> None:
    settings = get_settings()
    if destination.host and _endpoint(
        destination.protocol, destination.host, destination.port
    ) != _endpoint(data["protocol"], data["host"], data["port"]):
        # No saved secret goes to a different server, also not the one of the other
        # authentication type (the user could select that type again later).
        destination.password_enc = None
        destination.private_key_enc = None
        destination.key_passphrase_enc = None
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
    destination.recipients = data["recipients"] if data["protocol"] in MESSAGE_PROTOCOLS else ""
    destination.upload_mode = data["upload_mode"]
    destination.upload_interval_seconds = data["upload_interval_seconds"]
    destination.upload_schedule = data["upload_schedule"]
    if destination.message_image != data["message_image"] or data["upload_mode"] == "immediate":
        # A changed choice starts fresh with the next run.
        destination.message_wait_since = None
    destination.message_image = data["message_image"]
    destination.max_batch_size = data["max_batch_size"]
    destination.max_attempts = data["max_attempts"]
    destination.max_age_hours = data["max_age_hours"]
    destination.failure_threshold = data["failure_threshold"]
    destination.enabled = data["enabled"]

    if data["protocol"] in MESSAGE_PROTOCOLS:
        # Message destinations use the notification settings. Never keep file server credentials
        # (or a kept host key) on them.
        destination.password_enc = None
        destination.private_key_enc = None
        destination.key_passphrase_enc = None
        destination.host_key_fingerprint = None
        return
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
        # A replaced image was never sent: do not show it.
        .where(Transfer.destination_id == destination_id, Transfer.status != "superseded")
        .order_by(Transfer.created_at.desc())
        .limit(limit)
    ).all()


async def _run_destination_test(destination: Destination, db: Session) -> str:
    settings = get_settings()
    runtime = runtime_from_destination(destination, settings)
    payload = make_placeholder("connection test", localize(utcnow(), settings.zone))
    destination_id = destination.id
    # No transaction is open during the network test.
    db.commit()
    fingerprint = await asyncio.to_thread(test_remote, runtime, payload)
    if fingerprint and fingerprint != destination.host_key_fingerprint:
        # Keep the key only if no key is kept. Never replace a key that an upload worker kept at
        # the same time.
        db.execute(
            update(Destination)
            .where(Destination.id == destination_id, Destination.host_key_fingerprint.is_(None))
            .values(host_key_fingerprint=fingerprint)
        )
        db.commit()
        db.refresh(destination)
    if destination.protocol in MESSAGE_PROTOCOLS:
        return t("Test image sent via '{name}'.", name=destination.name)
    if fingerprint:
        return t(
            "Connection to '{name}' succeeded. Kept host key: {fingerprint}.",
            name=destination.name,
            fingerprint=fingerprint,
        )
    return t("Connection to '{name}' succeeded.", name=destination.name)


@router.get("/destinations", response_class=HTMLResponse, name="destinations")
async def destinations_view(request: Request, db: Session = Depends(get_db)):
    destinations = db.scalars(select(Destination).order_by(Destination.name)).all()
    return render(
        request,
        "destinations.html",
        destinations=destinations,
        usage=_camera_usage(db),
        queue=_queue_by_destination(db),
    )


def _queue_by_destination(db: Session) -> dict[int, dict[str, int]]:
    counts: dict[int, dict[str, int]] = {}
    rows = db.execute(
        select(Transfer.destination_id, Transfer.status, func.count()).group_by(
            Transfer.destination_id, Transfer.status
        )
    ).all()
    for destination_id, status, count in rows:
        entry = counts.setdefault(destination_id, {"pending": 0, "failed": 0})
        if status in ("pending", "in_progress"):
            entry["pending"] += count
        elif status in ("failed", "expired"):
            entry["failed"] += count
    return counts


def _camera_usage(db: Session) -> dict[int, list[str]]:
    """Camera names for each destination (only active links)."""
    usage: dict[int, list[str]] = {}
    rows = db.execute(
        select(CameraDestination.destination_id, Camera.name)
        .join(Camera, CameraDestination.camera_id == Camera.id)
        .where(CameraDestination.enabled.is_(True))
        .order_by(Camera.name)
    ).all()
    for destination_id, name in rows:
        usage.setdefault(destination_id, []).append(name)
    return usage


@router.get("/destinations/new", response_class=HTMLResponse, name="destination_new")
async def destination_new(request: Request, db: Session = Depends(get_db)):
    return render(
        request,
        "destination_form.html",
        message_defaults=_message_defaults(db),
        form=_form_new(),
        destination=None,
    )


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
        flash(
            request,
            t(
                "Destination '{name}' is created. To use it, open a camera. Then select this "
                "destination in “Destinations”.",
                name=destination.name,
            ),
        )
        _warn_long_gap(request, destination)
        if form.get("save_and_test") is not None:
            try:
                flash(request, await _run_destination_test(destination, db))
            except Exception as exc:
                flash(request, t("The connection test failed: {exc}", exc=exc), "error")
            return redirect_to(request, f"/destinations/{destination.id}/edit")
        return redirect_to(request, "/destinations")
    except ValueError as exc:
        db.rollback()
        return render(
            request,
            "destination_form.html",
            message_defaults=_message_defaults(db),
            form=data,
            destination=None,
            error=_error_text(exc, data),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )


@router.get(
    "/destinations/{destination_id}/edit", response_class=HTMLResponse, name="destination_edit"
)
async def destination_edit(destination_id: int, request: Request, db: Session = Depends(get_db)):
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
    return render(
        request,
        "destination_form.html",
        message_defaults=_message_defaults(db),
        form=_form_from_destination(destination),
        destination=destination,
        transfers=_recent_transfers(db, destination.id),
        usage=_camera_usage(db).get(destination.id, []),
    )


@router.post(
    "/destinations/{destination_id}/edit", response_class=HTMLResponse, name="destination_update"
)
async def destination_update(destination_id: int, request: Request, db: Session = Depends(get_db)):
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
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
        flash(request, t("Destination '{name}' is saved.", name=destination.name))
        _warn_long_gap(request, destination)
        if form.get("save_and_test") is not None:
            try:
                flash(request, await _run_destination_test(destination, db))
            except Exception as exc:
                flash(request, t("The connection test failed: {exc}", exc=exc), "error")
            return redirect_to(request, f"/destinations/{destination.id}/edit")
        return redirect_to(request, "/destinations")
    except ValueError as exc:
        db.rollback()
        destination = db.get(Destination, destination_id)
        return render(
            request,
            "destination_form.html",
            message_defaults=_message_defaults(db),
            form=data,
            destination=destination,
            transfers=_recent_transfers(db, destination_id),
            usage=_camera_usage(db).get(destination_id, []),
            error=_error_text(exc, data),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )


def _warn_long_gap(request: Request, destination: Destination) -> None:
    """Images that wait longer than their maximum age expire before the next run sends them."""
    if destination.protocol in MESSAGE_PROTOCOLS or destination.max_age_hours <= 0:
        return
    gap = 0.0
    if destination.upload_mode == "interval":
        gap = destination.upload_interval_seconds
    elif destination.upload_mode == "schedule":
        runs = next_cron_runs(
            destination.upload_schedule, get_settings().zone, datetime.now(UTC), count=32
        )
        gap = max(
            ((after - before).total_seconds() for before, after in pairwise(runs)),
            default=0.0,
        )
    if gap >= destination.max_age_hours * 3600:
        flash(
            request,
            t(
                "Between two send times there are up to {gap} h, but images expire after {hours} "
                "h. Increase “Give up after”, or some images are not sent.",
                gap=round(gap / 3600),
                hours=destination.max_age_hours,
            ),
            "warn",
        )


def _error_text(exc: ValueError, data: dict) -> str:
    message = str(exc)
    if data.get("password") or data.get("private_key") or data.get("key_passphrase"):
        message += " " + t("Passwords and keys are not kept: enter them again.")
    return message


@router.post("/destinations/{destination_id}/delete", name="destination_delete")
async def destination_delete(destination_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
    used_by = _camera_usage(db).get(destination.id, [])
    confirm = confirmation_page(
        request,
        form,
        title=t("Delete destination '{name}'?", name=destination.name),
        message=(
            (t("These cameras use it: {value}. ", value=", ".join(used_by)) if used_by else "")
            + t("The server removes the images in the queue for this destination.")
        ),
        button=t("Delete destination"),
        cancel="/destinations",
    )
    if confirm is not None:
        return confirm
    name = destination.name
    sync_destination(destination.id, False)
    db.delete(destination)
    db.commit()
    flash(request, t("Destination '{name}' is deleted.", name=name), "warn")
    return redirect_to(request, "/destinations")


@router.post("/destinations/{destination_id}/test", name="destination_test")
async def destination_test(destination_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
    try:
        flash(request, await _run_destination_test(destination, db))
    except Exception as exc:
        flash(request, t("The connection test failed: {exc}", exc=exc), "error")
    return redirect_to(request, f"/destinations/{destination.id}/edit")


@router.post("/destinations/{destination_id}/reset-host-key", name="destination_reset_host_key")
async def destination_reset_host_key(
    destination_id: int, request: Request, db: Session = Depends(get_db)
):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
    confirm = confirmation_page(
        request,
        form,
        title=t("Reset the kept SSH host key?"),
        message=t(
            "Do this only if you know that the key of the server changed. "
            "At the next connection, the server keeps the key that it gets."
        ),
        button=t("Reset host key"),
        cancel=f"/destinations/{destination.id}/edit",
        danger=False,
    )
    if confirm is not None:
        return confirm
    destination.host_key_fingerprint = None
    db.commit()
    flash(
        request, t("The kept SSH host key is removed. The next connection keeps a new key."), "warn"
    )
    return redirect_to(request, f"/destinations/{destination.id}/edit")


@router.post("/destinations/{destination_id}/retry-failed", name="destination_retry_failed")
async def destination_retry_failed(
    destination_id: int, request: Request, db: Session = Depends(get_db)
):
    form = await request.form()
    verify_csrf(request, form)
    destination = db.get(Destination, destination_id)
    if destination is None:
        raise HTTPException(404, t("Destination not found"))
    count = queue.retry_failed_for_destination(db, destination.id)
    db.commit()
    await wake_destinations({destination.id}, force=True)
    flash(request, t("{count} failed image(s) are in the queue again.", count=count))
    return redirect_to(request, f"/destinations/{destination.id}/edit")
