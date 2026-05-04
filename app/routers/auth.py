"""Admin authentication routes (login / logout).

The admin username + password live in ``.env`` (``ADMIN_USERNAME`` /
``ADMIN_PASSWORD``). They are NOT stored in the database.

On a successful POST /admin/login we issue a signed cookie
(``hd_admin``) with HttpOnly, SameSite=Lax, and (optionally) Secure
flags. The cookie is signed + time-limited via ``itsdangerous`` and
includes a fingerprint of the configured admin password so that
rotating ``ADMIN_PASSWORD`` in ``.env`` invalidates every previously
issued session.
"""

from __future__ import annotations

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.rate_limit import limiter
from app.security import (
    ADMIN_COOKIE_NAME,
    make_admin_token,
    verify_admin_credentials,
)

settings = get_settings()
router = APIRouter(tags=["auth"])
templates = Jinja2Templates(directory="app/templates")


def _set_admin_cookie(response: Response, username: str) -> None:
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=make_admin_token(username),
        max_age=settings.admin_session_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def _clear_admin_cookie(response: Response) -> None:
    response.delete_cookie(ADMIN_COOKIE_NAME, path="/")


@router.get("/admin/login", response_class=HTMLResponse, name="admin_login_get")
def login_form(request: Request, error: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {"error": error, "username": ""},
    )


@router.post("/admin/login", name="admin_login_post")
@limiter.limit("10/minute")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    username = (username or "").strip()

    if not verify_admin_credentials(username, password):
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {
                "error": "Invalid username or password.",
                "username": username,
            },
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    response = RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)
    _set_admin_cookie(response, username)
    return response


@router.post("/admin/logout", name="admin_logout")
def logout() -> RedirectResponse:
    response = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    _clear_admin_cookie(response)
    return response
