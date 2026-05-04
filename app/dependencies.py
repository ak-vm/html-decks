"""Reusable FastAPI dependencies (auth, common lookups).

The admin "user" is now a tiny in-memory principal – we don't hit the
database at all to check if the cookie is valid. Everything is signed
+ verified against the configured ``.env`` values.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request, status

from app.security import ADMIN_COOKIE_NAME, read_admin_token


@dataclass(frozen=True)
class AdminPrincipal:
    """The currently-authenticated admin (whose creds live in ``.env``)."""

    username: str


def get_current_admin(request: Request) -> AdminPrincipal:
    """Return the logged-in admin or raise 401.

    Used for write endpoints. For HTML pages we use a redirect helper
    inside the admin router instead so the user gets bounced to the
    login page rather than seeing a raw 401.
    """
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    username = read_admin_token(token)
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Cookie"},
        )
    return AdminPrincipal(username=username)


def get_optional_admin(request: Request) -> AdminPrincipal | None:
    """Same as ``get_current_admin`` but returns ``None`` instead of raising."""
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    username = read_admin_token(token)
    if username is None:
        return None
    return AdminPrincipal(username=username)
