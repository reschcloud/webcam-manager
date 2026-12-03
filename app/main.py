from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, appsettings
from .config import get_settings
from .crypto import session_secret
from .db import SessionLocal, get_db, run_migrations
from .logging_utils import configure_logging
from .scheduler import scheduler, start_scheduler, stop_scheduler
from .transfers import worker as transfer_worker
from .web import auth, cameras, dashboard, destinations, events
from .web import settings as settings_routes

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_PATHS = {"/login", "/healthz"}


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
    settings.ensure_dirs()
    run_migrations(settings)
    with SessionLocal() as db:
        appsettings.seed_defaults(db)
    await transfer_worker.start_transfer_workers(settings)
    await start_scheduler(settings)
    log.info("webcam-manager %s started", __version__)
    try:
        yield
    finally:
        await stop_scheduler()
        await transfer_worker.stop_transfer_workers()
        log.info("webcam-manager stopped")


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
    async def auth_and_headers(request: Request, call_next):
        root = request.scope.get("root_path", "") or ""
        path = request.url.path
        if root and path.startswith(root):
            path = path[len(root) :] or "/"
        is_public = path in PUBLIC_PATHS or path.startswith("/static/")
        settings = get_settings()
        session_user = request.session.get("user")
        if session_user and request.session.get("sv") != settings.session_version:
            request.session.clear()
            session_user = None
        if not is_public and not session_user:
            target = f"{root}/login" if root else "/login"
            query = request.url.query
            next_value = path + (f"?{query}" if query else "")
            return RedirectResponse(f"{target}?{urlencode({'next': next_value})}", status_code=303)
        response = await call_next(request)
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
        return response

    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret(settings.secret_key),
        session_cookie="wcm_session",
        max_age=settings.session_max_age,
        https_only=settings.cookie_secure,
        same_site="lax",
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
        except Exception as exc:
            return JSONResponse({"status": "error", "detail": str(exc)}, status_code=503)
        return {
            "status": "ok",
            "version": __version__,
            "scheduler": scheduler.running,
            "transfer_workers": len(transfer_worker._workers),
        }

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
                "Run scripts/gen-certs.sh or set WCM_TLS_MODE=off behind a proxy."
            )
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        ssl_certfile=str(ssl_certfile) if settings.tls_mode != "off" else None,
        ssl_keyfile=str(ssl_keyfile) if settings.tls_mode != "off" else None,
        root_path=settings.root_path,
        proxy_headers=False,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
