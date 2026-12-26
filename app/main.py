# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__, appsettings, i18n, tlscheck, updatecheck
from .config import get_settings
from .crypto import password_fingerprint, session_secret
from .db import SessionLocal, get_db, run_migrations
from .i18n import N_, t
from .logging_utils import configure_logging
from .notify import stop_dispatch
from .scheduler import scheduler, start_scheduler, stop_scheduler
from .transfers import worker as transfer_worker
from .web import auth, cameras, dashboard, destinations, events
from .web import settings as settings_routes
from .web.common import flash, redirect_to, render, request_path, safe_next

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
# Sign-in with the password (a form) or a passkey (JSON, ADR 0046)
LOGIN_PATHS = {"/login", "/login/passkey", "/login/passkey/options"}
PUBLIC_PATHS = {"/", "/healthz"} | LOGIN_PATHS
# The dashboard is public. Its camera previews must load without a session too.
PUBLIC_PATH_PATTERN = re.compile(r"/cameras/\d+/latest\.jpg")

# Limits for request bodies. A form after sign-in contains a maximum of one placeholder image
# (limit: max_download_bytes). The public sign-in form is very small.
LOGIN_BODY_LIMIT = 16 * 1024
FORM_BODY_OVERHEAD = 1024 * 1024


class BodyLimitMiddleware:
    """Refuse a request body that is too large before the app reads or stores it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        root = scope.get("root_path", "") or ""
        path = scope.get("path", "")
        if root and path.startswith(root):
            path = path[len(root) :] or "/"
        limit = (
            LOGIN_BODY_LIMIT
            if path in LOGIN_PATHS
            else settings.max_download_bytes + FORM_BODY_OVERHEAD
        )
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await _send_413(send)
            return
        if path == "/login" and not headers.get(b"content-type", b"").startswith(
            b"application/x-www-form-urlencoded"
        ):
            response = JSONResponse({"error": "unsupported content type"}, status_code=415)
            await response(scope, receive, send)
            return

        received = 0
        too_large = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    raise _BodyTooLarge
            return message

        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await _send_413(send)
        except Exception:
            if too_large and not started:
                await _send_413(send)
                return
            raise


class _BodyTooLarge(Exception):
    pass


async def _send_413(send: Send) -> None:
    body = b'{"error":"request body too large"}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def is_fetch(request: Request) -> bool:
    return request.headers.get("x-requested-with", "").lower() == "fetch"


ERROR_TEXT = {
    400: (N_("Bad request"), N_("The server cannot process the request.")),
    403: (N_("Not permitted"), N_("You cannot do this action.")),
    404: (N_("Not found"), N_("The page or the item does not exist.")),
    405: (N_("Not permitted"), N_("This address does not accept this type of request.")),
    413: (N_("Too large"), N_("The data that you sent is too large.")),
    500: (N_("Something went wrong"), N_("An unexpected error occurred. Details are in the log.")),
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.insecure_reasons:
        message = "insecure configuration: " + "; ".join(settings.insecure_reasons)
        if not settings.allow_insecure_defaults:
            raise RuntimeError(
                message + " (set WCM_ALLOW_INSECURE_DEFAULTS=true only for local development)"
            )
        log.warning("%s (allowed by WCM_ALLOW_INSECURE_DEFAULTS)", message)
    if settings.using_legacy_password_hash:
        log.warning(
            "WCM_ADMIN_PASSWORD_HASH is deprecated: set WCM_ADMIN_PASSWORD in .env to the "
            "password in plain text and remove the hash line"
        )
    elif settings.admin_password_hash:
        log.warning("WCM_ADMIN_PASSWORD_HASH is ignored: WCM_ADMIN_PASSWORD applies; remove it")
    settings.ensure_dirs()
    tlscheck.remember_served_certificate(settings)
    run_migrations(settings)
    with SessionLocal() as db:
        appsettings.seed_defaults(db)
        updatecheck.load_preferences(db)
    await transfer_worker.start_transfer_workers(settings)
    await start_scheduler(settings)
    log.info("webcam-manager %s started", __version__)
    try:
        yield
    finally:
        await stop_scheduler()
        await transfer_worker.stop_transfer_workers()
        await stop_dispatch()
        log.info("webcam-manager stopped")


def _session_fresh(issued_at, max_age: int) -> bool:
    try:
        issued = int(issued_at)
    except (TypeError, ValueError):
        return False
    return 0 <= time.time() - issued <= max_age


def _same_origin_referer(request: Request) -> str | None:
    from urllib.parse import urlsplit

    referer = request.headers.get("referer")
    if not referer:
        return None
    parts = urlsplit(referer)
    if parts.netloc and parts.netloc != request.headers.get("host", ""):
        return None
    path = parts.path
    root = request.scope.get("root_path", "") or ""
    if root and path.startswith(root):
        path = path[len(root) :] or "/"
    return safe_next(path + (f"?{parts.query}" if parts.query else ""))


def _client_is_trusted(request: Request) -> bool:
    settings = get_settings()
    if not settings.trusted_networks or request.client is None:
        return False
    from ipaddress import ip_address

    try:
        peer = ip_address(request.client.host)
    except ValueError:
        return False
    return any(peer in network for network in settings.trusted_networks)


def _effective_scheme(request: Request) -> str:
    if request.url.scheme == "https":
        return "https"
    if _client_is_trusted(request):
        forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.url.scheme


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Webcam Manager",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def language_auth_and_headers(request: Request, call_next):
        token = i18n.activate(
            i18n.negotiate(request.cookies.get(i18n.COOKIE), request.headers.get("accept-language"))
        )
        try:
            return await auth_and_headers(request, call_next)
        finally:
            i18n.deactivate(token)

    async def auth_and_headers(request: Request, call_next):
        root = request.scope.get("root_path", "") or ""
        path = request.url.path
        if root and path.startswith(root):
            path = path[len(root) :] or "/"
        is_public = (
            path in PUBLIC_PATHS
            or path.startswith("/static/")
            or PUBLIC_PATH_PATTERN.fullmatch(path) is not None
        )
        settings = get_settings()
        session_user = request.session.get("user")
        had_session = bool(session_user)
        if session_user:
            lifetime = (
                settings.remember_max_age
                if request.session.get("remember")
                else settings.session_max_age
            )
            if (
                request.session.get("sv") != settings.session_version
                or request.session.get("pw") != password_fingerprint(settings)
                or not _session_fresh(request.session.get("iat"), lifetime)
            ):
                # The version or the password changed, or the session reached its maximum
                # life. The cookie expiry moves with each response, so it is not sufficient
                # alone.
                request.session.clear()
                session_user = None
        if not session_user and auth.restore_remember(request):
            session_user = request.session.get("user")
        if session_user and not path.startswith("/static/") and await auth.passkey_deleted(request):
            request.session.clear()
            session_user = None
        clear_remember = (
            bool(request.cookies.get(auth.REMEMBER_COOKIE))
            and not session_user
            and not (path in LOGIN_PATHS and request.method == "POST")
        )
        if not is_public and not session_user:
            if is_fetch(request):
                response = JSONResponse(
                    {"error": i18n.t("Your session is expired. Load the page again and sign in.")},
                    status_code=401,
                )
                if clear_remember:
                    auth.clear_remember_cookie(response)
                return response
            target = f"{root}/login" if root else "/login"
            query = request.url.query
            params = {"next": path + (f"?{query}" if query else "")}
            if had_session or request.method != "GET":
                params["expired"] = "1"
            response = RedirectResponse(f"{target}?{urlencode(params)}", status_code=303)
            if clear_remember:
                auth.clear_remember_cookie(response)
            return response
        response = await call_next(request)
        if clear_remember:
            auth.clear_remember_cookie(response)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if _effective_scheme(request) == "https":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if not path.startswith("/static/"):
            # Admin pages contain the configuration. Do not keep them in shared caches or in the
            # back/forward cache after sign-out.
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret(settings.secret_key),
        session_cookie="wcm_session",
        max_age=settings.session_max_age,
        https_only=settings.cookie_secure,
        same_site="lax",
    )

    app.add_middleware(BodyLimitMiddleware)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        detail = str(exc.detail) if exc.detail else None
        csrf_failed = exc.status_code == 403 and detail == "CSRF validation failed"
        if csrf_failed:
            detail = t(
                "The form was not current. This occurs, for example, after you sign in "
                "again in a different tab. Type your changes again and save."
            )
        if csrf_failed and not is_fetch(request) and not request.session.get("user"):
            # The sign-in page was open for too long: show a new one, not a JSON text.
            return redirect_to(request, "/login?expired=1")
        if is_fetch(request) or not request.session.get("user"):
            return JSONResponse(
                {"error": detail or "HTTP error", "detail": detail},
                status_code=exc.status_code,
                headers=getattr(exc, "headers", None),
            )
        if csrf_failed and request.method == "POST":
            back = _same_origin_referer(request)
            if back:
                flash(request, detail or "", "error")
                return redirect_to(request, back)
        title, message = ERROR_TEXT.get(exc.status_code, (N_("Error"), N_("The request failed.")))
        return render(
            request,
            "error.html",
            title=t(title),
            message=detail or t(message),
            back=_same_origin_referer(request),
            status_code=exc.status_code,
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request_path(request))
        if is_fetch(request) or not request.session.get("user"):
            return JSONResponse({"error": "internal error"}, status_code=500)
        title, message = ERROR_TEXT[500]
        return render(
            request, "error.html", title=t(title), message=t(message), back=None, status_code=500
        )

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(auth.router)
    app.include_router(dashboard.router)
    app.include_router(cameras.router)
    app.include_router(destinations.router)
    app.include_router(events.router)
    app.include_router(settings_routes.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz(db: Session = Depends(get_db)):
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            log.exception("health check: database unavailable")
            return JSONResponse(
                {"status": "error", "detail": "database unavailable"}, status_code=503
            )
        if settings.scheduler_enabled and not scheduler.running:
            return JSONResponse(
                {"status": "error", "detail": "scheduler is not running"}, status_code=503
            )
        # The route is public: no version and no details.
        return {"status": "ok"}

    return app


app = create_app()


def run() -> None:
    settings = get_settings()
    ssl_certfile = settings.ssl_certfile
    ssl_keyfile = settings.ssl_keyfile
    if settings.tls_mode != "off":
        if (
            ssl_certfile is None
            or ssl_keyfile is None
            or not Path(ssl_certfile).exists()
            or not Path(ssl_keyfile).exists()
        ):
            raise SystemExit(
                "TLS is enabled but the certificate/key files are missing. "
                "Run scripts/gen-certs.sh or set WCM_TLS=off behind a proxy."
            )
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.listen_port,
        ssl_certfile=str(ssl_certfile) if settings.tls_mode != "off" else None,
        ssl_keyfile=str(ssl_keyfile) if settings.tls_mode != "off" else None,
        root_path=settings.root_path,
        proxy_headers=False,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
