# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import appsettings, i18n, passkeys, storage, updatecheck
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..i18n import N_, t
from ..models import Passkey
from ..notify import send_test_email, send_test_telegram
from .auth import confirm_password, credential_of, set_remember_cookie
from .cameras import read_fallback_upload
from .common import (
    confirmation_page,
    flash,
    form_bool,
    form_int,
    form_text,
    placeholder_response,
    redirect_to,
    render,
    safe_next,
    verify_csrf,
)

router = APIRouter()

TOGGLES = (
    "notify_camera_offline",
    "notify_camera_recovery",
    "notify_camera_stale",
    "notify_destination_offline",
    "notify_destination_recovery",
    "notify_fallback_failed",
    "notify_uploads_expired",
    "notify_disk_low",
    "notify_tls_expiring",
)
TOGGLE_LABELS = {
    "notify_camera_offline": N_("Camera offline"),
    "notify_camera_recovery": N_("Camera recovered"),
    "notify_camera_stale": N_("Image unchanged"),
    "notify_destination_offline": N_("Destination offline"),
    "notify_destination_recovery": N_("Destination recovered"),
    "notify_fallback_failed": N_("Placeholder not sent"),
    "notify_uploads_expired": N_("Images not sent"),
    "notify_disk_low": N_("Disk almost full"),
    "notify_tls_expiring": N_("Certificate expires soon"),
}


def _values(db: Session) -> dict[str, object]:
    values: dict[str, object] = {
        key: appsettings.get_setting(db, key) or "" for key in appsettings.DEFAULTS
    }
    values["has_smtp_password"] = bool(appsettings.get_setting(db, "smtp_password_enc"))
    values["has_default_fallback"] = storage.default_fallback_path(get_settings()).exists()
    values["has_telegram_token"] = bool(appsettings.get_setting(db, "telegram_bot_token_enc"))
    return values


def _values_from_form(db: Session, form) -> dict[str, object]:
    """Keep the values that the user sent (not the secrets) when the validation fails."""
    base = _values(db)
    values = dict(base)
    for key in (
        "smtp_host",
        "smtp_port",
        "smtp_user",
        "smtp_from",
        "smtp_to",
        "smtp_mode",
        "telegram_chat_ids",
        "snapshot_retention_days",
        "event_retention_days",
        "stats_retention_days",
        "cache_quota_mb",
    ):
        values[key] = form_text(form, key, str(base.get(key, "")))
    values["smtp_enabled"] = "true" if form_bool(form, "smtp_enabled") else "false"
    values["telegram_enabled"] = "true" if form_bool(form, "telegram_enabled") else "false"
    values["has_smtp_password"] = bool(
        form.get("smtp_password")
        or (base["has_smtp_password"] and not form_bool(form, "clear_smtp_password"))
    )
    values["has_telegram_token"] = bool(
        form.get("telegram_bot_token")
        or (base["has_telegram_token"] and not form_bool(form, "clear_telegram_token"))
    )
    for toggle in TOGGLES:
        values[toggle] = "true" if form_bool(form, toggle) else "false"
    return values


def _page_context(request: Request, db: Session) -> dict[str, Any]:
    preference = request.cookies.get(i18n.COOKIE)
    return {
        "toggles": [(toggle, TOGGLE_LABELS[toggle]) for toggle in TOGGLES],
        "tz": get_settings().tz,
        "updates": {
            "release_build": updatecheck.is_release_build(),
            "env_enabled": updatecheck.env_enabled(),
            "ui_enabled": updatecheck.ui_enabled(),
            "checked_at": updatecheck.checked_at(),
        },
        "passkeys": db.scalars(select(Passkey).order_by(Passkey.id)).all(),
        "language_choice": preference if preference in i18n.LANGUAGES else "auto",
    }


@router.get("/settings", response_class=HTMLResponse, name="settings_page")
async def settings_view(request: Request, db: Session = Depends(get_db)):
    return render(request, "settings.html", values=_values(db), **_page_context(request, db))


@router.get("/settings/placeholder.jpg", name="settings_placeholder")
async def settings_placeholder():
    return await placeholder_response(t("Camera name"), None)


@router.post("/settings", response_class=HTMLResponse, name="settings_save")
async def settings_save(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    settings = get_settings()
    submitted = _values_from_form(db, form)
    try:
        # Decode the upload before the database write (no await during a write).
        placeholder = await read_fallback_upload(form)
        smtp_enabled = form_bool(form, "smtp_enabled")
        smtp_host = form_text(form, "smtp_host")
        smtp_port = form_int(form, "smtp_port", 587)
        smtp_user = form_text(form, "smtp_user")
        smtp_from = form_text(form, "smtp_from")
        smtp_to = form_text(form, "smtp_to")
        smtp_mode = form_text(form, "smtp_mode", "starttls")
        if not 1 <= smtp_port <= 65535:
            raise ValueError(t("SMTP port must be between 1 and 65535."))
        if smtp_mode not in {"starttls", "ssl", "plain"}:
            raise ValueError(t("Unknown SMTP security mode."))
        if smtp_mode == "plain" and smtp_user:
            raise ValueError(t("Sign-in requires STARTTLS or SSL/TLS encryption."))
        if smtp_enabled and (not smtp_host or not smtp_to or not (smtp_from or smtp_user)):
            raise ValueError(t("Email needs a server, sender and recipients."))
        stored_host = (appsettings.get_setting(db, "smtp_host") or "").strip().lower()
        stored_port = appsettings.get_int(db, "smtp_port", 587)
        if (
            appsettings.get_setting(db, "smtp_password_enc")
            and (stored_host, stored_port) != (smtp_host.strip().lower(), smtp_port)
            and not form.get("smtp_password")
            and not form_bool(form, "clear_smtp_password")
        ):
            # The saved password must not follow a new mail server.
            raise ValueError(
                t(
                    "The SMTP server changed: enter the SMTP password again (or remove the "
                    "stored one)."
                )
            )

        telegram_enabled = form_bool(form, "telegram_enabled")
        telegram_chat_ids = form_text(form, "telegram_chat_ids")
        existing_token = appsettings.get_setting(db, "telegram_bot_token_enc")
        new_token = str(form.get("telegram_bot_token", ""))
        if form_bool(form, "clear_telegram_token"):
            existing_token = ""
        if telegram_enabled and not telegram_chat_ids:
            raise ValueError(t("Enabled Telegram requires at least one chat ID."))
        if telegram_enabled and not new_token and not existing_token:
            raise ValueError(t("Enabled Telegram requires a bot token."))

        snapshot_retention = form_int(
            form, "snapshot_retention_days", appsettings.get_int(db, "snapshot_retention_days", 30)
        )
        event_retention = form_int(
            form, "event_retention_days", appsettings.get_int(db, "event_retention_days", 90)
        )
        stats_retention = form_int(
            form, "stats_retention_days", appsettings.get_int(db, "stats_retention_days", 400)
        )
        quota = form_int(form, "cache_quota_mb", appsettings.get_int(db, "cache_quota_mb", 0))
        if not 0 <= snapshot_retention <= 3650:
            raise ValueError(t("Snapshot retention must be between 0 and 3650 days."))
        if not 0 <= event_retention <= 3650:
            raise ValueError(t("Event retention must be between 0 and 3650 days."))
        if not 0 <= stats_retention <= 3650:
            raise ValueError(t("Stats retention must be between 0 and 3650 days."))
        if not 0 <= quota <= 10_000_000:
            raise ValueError(t("Cache quota must be between 0 and 10000000 MB."))

        appsettings.set_setting(db, "smtp_enabled", "true" if smtp_enabled else "false")
        appsettings.set_setting(db, "smtp_host", smtp_host)
        appsettings.set_setting(db, "smtp_port", str(smtp_port))
        appsettings.set_setting(db, "smtp_user", smtp_user)
        appsettings.set_setting(db, "smtp_from", smtp_from)
        appsettings.set_setting(db, "smtp_to", smtp_to)
        appsettings.set_setting(db, "smtp_mode", smtp_mode)
        password = str(form.get("smtp_password", ""))
        if password:
            appsettings.set_setting(db, "smtp_password_enc", encrypt(settings, password) or "")
        elif form_bool(form, "clear_smtp_password"):
            appsettings.set_setting(db, "smtp_password_enc", "")

        appsettings.set_setting(db, "telegram_enabled", "true" if telegram_enabled else "false")
        appsettings.set_setting(db, "telegram_chat_ids", telegram_chat_ids)
        if new_token:
            appsettings.set_setting(
                db, "telegram_bot_token_enc", encrypt(settings, new_token) or ""
            )
        elif form_bool(form, "clear_telegram_token"):
            appsettings.set_setting(db, "telegram_bot_token_enc", "")

        for toggle in TOGGLES:
            appsettings.set_setting(db, toggle, "true" if form_bool(form, toggle) else "false")
        appsettings.set_setting(db, "snapshot_retention_days", str(snapshot_retention))
        appsettings.set_setting(db, "event_retention_days", str(event_retention))
        appsettings.set_setting(db, "stats_retention_days", str(stats_retention))
        appsettings.set_setting(db, "cache_quota_mb", str(quota))
        if placeholder is not None:
            storage.save_default_fallback(settings, placeholder.data)
        elif form_bool(form, "clear_default_fallback"):
            storage.delete_default_fallback(settings)
        db.commit()
        flash(request, t("The settings are saved."))
        if form.get("test_email") is not None:
            try:
                await send_test_email()
                flash(request, t("The test email is sent."))
            except Exception as exc:
                flash(request, t("The test email failed: {exc}", exc=exc), "error")
        if form.get("test_telegram") is not None:
            try:
                await send_test_telegram()
                flash(request, t("The test Telegram message is sent."))
            except Exception as exc:
                flash(request, t("The test Telegram message failed: {exc}", exc=exc), "error")
        return redirect_to(request, "/settings")
    except ValueError as exc:
        return render(
            request,
            "settings.html",
            values=submitted,
            error=str(exc),
            status_code=400,
            **_page_context(request, db),
        )


@router.post("/settings/updates", name="settings_updates")
async def settings_updates(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    updatecheck.save_enabled(db, form_bool(form, "update_check"))
    if form.get("check_now") is None:
        flash(request, t("The settings are saved."))
        return redirect_to(request, "/settings#updates_heading")
    result = await updatecheck.check_for_update(force=True)
    notice = updatecheck.notice()
    if result == "available" and notice is not None:
        flash(request, t("Version {version} is available.", version=notice.version))
    elif result == "current":
        flash(request, t("Webcam Manager is up to date."))
    elif result == "failed":
        flash(request, t("GitHub could not be reached. Try again later."), "warn")
    else:
        flash(request, t("The check for new releases is switched off."), "warn")
    return redirect_to(request, "/settings#updates_heading")


@router.post("/settings/passkeys/options", name="settings_passkey_options")
async def settings_passkey_options(
    request: Request, payload: dict = Body(), db: Session = Depends(get_db)
):
    """First step of a new passkey. An open session is not sufficient: it needs the password."""
    verify_csrf(request, payload)
    await confirm_password(request, payload.get("password"))
    return passkeys.registration_options(db, request)


@router.post("/settings/passkeys", name="settings_passkey_add")
async def settings_passkey_add(
    request: Request, payload: dict = Body(), db: Session = Depends(get_db)
):
    verify_csrf(request, payload)
    name = str(payload.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        raise HTTPException(400, t("Type a name with a maximum of 80 characters."))
    row = passkeys.register(db, name, credential_of(payload))
    flash(request, t("Passkey '{name}' is added.", name=row.name))
    return {"ok": True}


@router.post("/settings/passkeys/{passkey_id}/delete", name="settings_passkey_delete")
async def settings_passkey_delete(passkey_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    row = db.get(Passkey, passkey_id)
    if row is None:
        raise HTTPException(404, t("Passkey not found"))
    confirm = confirmation_page(
        request,
        form,
        title=t("Delete passkey '{name}'?", name=row.name),
        message=t("Other devices that used this passkey to sign in are signed out."),
        button=t("Delete passkey"),
        cancel="/settings#passkeys",
    )
    if confirm is not None:
        return confirm
    name, credential_id = row.name, row.credential_id
    db.delete(row)
    db.commit()
    flash(
        request,
        t("Passkey '{name}' is deleted. Delete it in your password manager too.", name=name),
        "warn",
    )
    response = redirect_to(request, "/settings#passkeys")
    # This device stays signed in, also if the deleted passkey started its session.
    if request.session.get("passkey") == credential_id:
        del request.session["passkey"]
        if request.session.get("remember"):
            set_remember_cookie(request, response, get_settings())
    return response


@router.post("/settings/language", name="settings_language")
async def settings_language(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    choice = str(form.get("language", "auto"))
    response = redirect_to(request, "/settings#appearance_heading")
    if choice in i18n.LANGUAGES:
        response.set_cookie(
            i18n.COOKIE,
            choice,
            max_age=i18n.COOKIE_MAX_AGE,
            path="/",
            secure=get_settings().cookie_secure,
            httponly=True,
            samesite="lax",
        )
    else:
        response.delete_cookie(i18n.COOKIE, path="/")
    return response


@router.post("/update/dismiss", name="update_dismiss")
async def update_dismiss(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    updatecheck.dismiss(db, str(form.get("version", "")))
    return redirect_to(request, safe_next(str(form.get("next", "/"))))
