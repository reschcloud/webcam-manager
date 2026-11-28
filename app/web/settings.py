from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import appsettings
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..notify import send_test_email, send_test_telegram
from .common import (
    flash,
    form_bool,
    form_int,
    form_text,
    redirect_to,
    render,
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
)


def _values(db: Session) -> dict[str, object]:
    values: dict[str, object] = {
        key: appsettings.get_setting(db, key) or "" for key in appsettings.DEFAULTS
    }
    values["has_smtp_password"] = bool(appsettings.get_setting(db, "smtp_password_enc"))
    values["has_telegram_token"] = bool(appsettings.get_setting(db, "telegram_bot_token_enc"))
    return values


@router.get("/settings", response_class=HTMLResponse, name="settings_page")
async def settings_view(request: Request, db: Session = Depends(get_db)):
    return render(
        request,
        "settings.html",
        values=_values(db),
        toggles=TOGGLES,
        tz=get_settings().tz,
    )


@router.post("/settings", response_class=HTMLResponse, name="settings_save")
async def settings_save(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    settings = get_settings()
    try:
        smtp_enabled = form_bool(form, "smtp_enabled")
        smtp_host = form_text(form, "smtp_host")
        smtp_port = form_int(form, "smtp_port", 587)
        smtp_user = form_text(form, "smtp_user")
        smtp_from = form_text(form, "smtp_from")
        smtp_to = form_text(form, "smtp_to")
        smtp_mode = form_text(form, "smtp_mode", "starttls")
        if not 1 <= smtp_port <= 65535:
            raise ValueError("SMTP port must be between 1 and 65535.")
        if smtp_mode not in {"starttls", "ssl", "plain"}:
            raise ValueError("Unknown SMTP security mode.")
        if smtp_enabled and (not smtp_host or not smtp_to or not (smtp_from or smtp_user)):
            raise ValueError("Enabled SMTP requires host, sender and recipients.")

        telegram_enabled = form_bool(form, "telegram_enabled")
        telegram_chat_ids = form_text(form, "telegram_chat_ids")
        existing_token = appsettings.get_setting(db, "telegram_bot_token_enc")
        new_token = str(form.get("telegram_bot_token", ""))
        if form_bool(form, "clear_telegram_token"):
            existing_token = ""
        if telegram_enabled and not telegram_chat_ids:
            raise ValueError("Enabled Telegram requires at least one chat ID.")
        if telegram_enabled and not new_token and not existing_token:
            raise ValueError("Enabled Telegram requires a bot token.")

        snapshot_retention = form_int(form, "snapshot_retention_days", 30)
        event_retention = form_int(form, "event_retention_days", 90)
        stats_retention = form_int(form, "stats_retention_days", 400)
        quota = form_int(form, "cache_quota_mb", 0)
        if not 0 <= snapshot_retention <= 3650:
            raise ValueError("Snapshot retention must be between 0 and 3650 days.")
        if not 0 <= event_retention <= 3650:
            raise ValueError("Event retention must be between 0 and 3650 days.")
        if not 0 <= stats_retention <= 3650:
            raise ValueError("Stats retention must be between 0 and 3650 days.")
        if not 0 <= quota <= 10_000_000:
            raise ValueError("Cache quota must be between 0 and 10000000 MB.")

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
        db.commit()
        flash(request, "Settings saved.")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return redirect_to(request, "/settings")


@router.post("/settings/test-email", name="settings_test_email")
async def settings_test_email(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    try:
        await send_test_email()
        flash(request, "Test email sent.")
    except Exception as exc:
        flash(request, f"Test email failed: {exc}", "error")
    return redirect_to(request, "/settings")


@router.post("/settings/test-telegram", name="settings_test_telegram")
async def settings_test_telegram(request: Request):
    form = await request.form()
    verify_csrf(request, form)
    try:
        await send_test_telegram()
        flash(request, "Test Telegram message sent.")
    except Exception as exc:
        flash(request, f"Test Telegram message failed: {exc}", "error")
    return redirect_to(request, "/settings")
