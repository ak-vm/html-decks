"""FastAPI application factory for html_decks.

Wires together:
* Routers     : auth, admin, public
* Middleware  : security headers, rate-limit error handler, optional HTTPS redirect
* Static      : ``/static`` for admin assets (CSS only)
* Lifespan    : enforce UTC, validate config, create tables on first start
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.config import get_settings
from app.database import Base, engine
from app.rate_limit import limiter
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from app.routers import public as public_router

settings = get_settings()
log = logging.getLogger("html_decks")


# Force the whole process to UTC. We do this at import time so any code
# that touches `time.localtime()` / `datetime.now()` (libraries, log
# formatters, etc.) sees UTC. The shell wrapper (`make run-prod`) also
# sets TZ=UTC so child processes inherit it.
os.environ.setdefault("TZ", "UTC")
if hasattr(time, "tzset"):
    time.tzset()


_PLACEHOLDER_SECRET = "change-me-to-a-long-random-string"
_PLACEHOLDER_PASSWORD = "change-me-on-first-run"


def _validate_runtime_config() -> None:
    """Refuse to boot in production with weak / placeholder secrets.

    In development we only log warnings so the local-first experience
    stays friction-free.
    """
    problems: list[str] = []

    if not settings.admin_username:
        problems.append("ADMIN_USERNAME is empty")
    if not settings.admin_password:
        problems.append("ADMIN_PASSWORD is empty")
    if settings.admin_password == _PLACEHOLDER_PASSWORD:
        problems.append("ADMIN_PASSWORD is still the example placeholder")
    if len(settings.admin_password) < 8:
        problems.append("ADMIN_PASSWORD must be at least 8 characters")
    if settings.secret_key == _PLACEHOLDER_SECRET or len(settings.secret_key) < 32:
        problems.append("SECRET_KEY must be a strong unique string (>=32 chars)")
    if settings.is_production and not settings.cookie_secure:
        problems.append("COOKIE_SECURE must be 1 in production (HTTPS only)")

    if not problems:
        return

    msg = "Refusing to start: " + "; ".join(problems)
    if settings.is_production:
        raise RuntimeError(msg)
    log.warning("Insecure config detected (dev mode, continuing): %s", "; ".join(problems))


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply a conservative set of security headers to every response.

    For ``/admin/...`` paths we additionally send a strict Cache-Control
    header so the browser does NOT keep an authenticated page in its
    history / bfcache. Without this, after logging out the user could
    hit the forward button and have the browser restore the cached
    admin page (the cookie is gone server-side, but the cached HTML is
    served from the browser memory cache → authentication bypass).

    Notes on the CSP for deck pages: deck HTML files are user-uploaded
    by the (trusted) admin and may include inline scripts/styles, so we
    allow ``'unsafe-inline'`` for script/style. We also allow gtag
    domains so the optional GA snippet works. Tighten this further in
    your reverse proxy if you want stricter rules.
    """

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=()",
        )
        if settings.is_production and settings.cookie_secure:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )

        path = request.url.path
        # No-store for the entire admin namespace AND the public
        # password gate. This prevents browsers from showing a cached
        # authenticated page after the cookie is invalidated (back/
        # forward navigation, bfcache restore).
        if path == "/" or path.startswith("/admin") or path.startswith("/s/"):
            response.headers["Cache-Control"] = (
                "no-store, no-cache, must-revalidate, private, max-age=0"
            )
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

        # CSP allows gtag (Google Analytics) domains so the optional
        # GA snippet injected into deck pages works without violations.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "img-src 'self' data: blob: https://www.googletagmanager.com https://www.google-analytics.com; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline' https://www.googletagmanager.com https://www.google-analytics.com; "
            "connect-src 'self' https://www.google-analytics.com https://*.analytics.google.com https://*.googletagmanager.com; "
            "font-src 'self' data:; "
            "frame-ancestors 'self'; "
            "base-uri 'self'",
        )
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_runtime_config()
    # Import models so they are registered on Base.metadata before create_all.
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="html_decks",
        version="0.1.0",
        description="Self-hosted, password-protected HTML deck sharing.",
        docs_url="/admin/docs" if not settings.is_production else None,
        redoc_url=None,
        openapi_url="/admin/openapi.json" if not settings.is_production else None,
        lifespan=lifespan,
    )

    # Security middleware
    app.add_middleware(SecurityHeadersMiddleware)

    # If you put the app behind a fixed hostname, configure
    # TrustedHostMiddleware in deployment / reverse proxy. We don't add
    # it here so local dev (and ALB health checks) work out of the box.

    # Rate limiting: shared limiter instance attached to app.state so
    # the slowapi exception handler can inject Retry-After headers.
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    # Static files (admin CSS only — no public static)
    app.mount(
        "/static",
        StaticFiles(directory="app/static"),
        name="static",
    )

    # Routers
    app.include_router(auth_router.router)
    app.include_router(admin_router.router)
    app.include_router(public_router.router)

    @app.get("/", include_in_schema=False)
    def root():
        # Friendly redirect: admins go to dashboard (auth-gated),
        # everyone else gets a tiny info page.
        return RedirectResponse(url="/admin", status_code=303)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok"}

    @app.exception_handler(404)
    async def not_found(request: Request, exc):  # noqa: ANN001
        # Generic 404 -- avoids leaking which share tokens / deck slugs exist.
        if request.url.path.startswith("/s/"):
            return HTMLResponse(
                "<h1>Not found</h1><p>This share link is invalid or has been revoked.</p>",
                status_code=404,
            )
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    return app


app = create_app()
