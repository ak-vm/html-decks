"""Security helpers: password hashing, signed cookie sessions, slug/filename sanitisation.

Design notes
------------
* **Admin credentials live in ``.env`` only** (``ADMIN_USERNAME`` /
  ``ADMIN_PASSWORD``). They are NEVER persisted to the database. The
  comparison uses ``hmac.compare_digest`` (constant-time).
* The admin session is a signed cookie that contains:
    - the admin username
    - a short fingerprint of the configured admin password
  If the operator changes ``ADMIN_PASSWORD`` in ``.env`` and restarts
  the app, all previously-issued admin cookies become invalid (the
  fingerprint stops matching), forcing a fresh login.
* **Folder share passwords** are still bcrypt-hashed because they ARE
  persisted in the database (rows in ``folders``).
* Visitor unlock state for a shared folder is stored in a separate
  signed cookie (``hd_unlock``) scoped to ``/s``.
* Filenames provided by the user are *never* trusted on disk. We
  generate our own UUID-based filename and only keep the user's name
  for display.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
import uuid
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from passlib.context import CryptContext

from app.config import get_settings

settings = get_settings()

# bcrypt is used for FOLDER share passwords (which we persist).
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__rounds=12)

# Two independent serializers => leaking one cookie can't unlock the other domain.
_admin_serializer = URLSafeTimedSerializer(settings.secret_key, salt="hd-admin-v1")
_unlock_serializer = URLSafeTimedSerializer(settings.secret_key, salt="hd-unlock-v1")

ADMIN_COOKIE_NAME = "hd_admin"
UNLOCK_COOKIE_NAME = "hd_unlock"


# ----------------------------------------------------------------------
# Folder-share password hashing (DB-backed)
# ----------------------------------------------------------------------
def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return pwd_context.verify(plain, hashed)
    except (ValueError, TypeError):
        return False


# ----------------------------------------------------------------------
# Admin credential check (env-backed, constant-time)
# ----------------------------------------------------------------------
def _admin_password_fingerprint() -> str:
    """Short, deterministic tag of the configured admin password.

    Used so that changing ``ADMIN_PASSWORD`` in ``.env`` invalidates
    every previously-issued session cookie.
    """
    s = get_settings()
    digest = hashlib.sha256(
        (s.admin_password + "|" + s.secret_key).encode("utf-8")
    ).hexdigest()
    return digest[:12]


def verify_admin_credentials(username: str, password: str) -> bool:
    """Compare the submitted username + password against the values
    in ``.env`` using constant-time comparison."""
    s = get_settings()
    expected_user = (s.admin_username or "").encode("utf-8")
    expected_pass = (s.admin_password or "").encode("utf-8")
    submitted_user = (username or "").encode("utf-8")
    submitted_pass = (password or "").encode("utf-8")
    user_ok = hmac.compare_digest(submitted_user, expected_user)
    pass_ok = hmac.compare_digest(submitted_pass, expected_pass)
    # Refuse the placeholder password even if it happens to match.
    if expected_pass == b"change-me-on-first-run" or not expected_pass or not expected_user:
        return False
    return user_ok and pass_ok


# ----------------------------------------------------------------------
# Admin session cookies (no DB lookup)
# ----------------------------------------------------------------------
def make_admin_token(username: str) -> str:
    return _admin_serializer.dumps({"u": username, "fp": _admin_password_fingerprint()})


def read_admin_token(token: str) -> str | None:
    """Return the admin username if the token is valid, unexpired, and
    its fingerprint still matches the current ``ADMIN_PASSWORD``."""
    if not token:
        return None
    try:
        data: dict[str, Any] = _admin_serializer.loads(
            token, max_age=settings.admin_session_minutes * 60
        )
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("fp") != _admin_password_fingerprint():
        return None
    username = data.get("u")
    if not isinstance(username, str):
        return None
    # Final sanity check: the signed username must still be the configured admin.
    if not hmac.compare_digest(
        username.encode("utf-8"), (get_settings().admin_username or "").encode("utf-8")
    ):
        return None
    return username


# ----------------------------------------------------------------------
# Folder unlock cookie (per-share, set after correct password)
# ----------------------------------------------------------------------
def make_unlock_token(share_tokens: list[str]) -> str:
    cleaned = sorted({t for t in share_tokens if t})
    return _unlock_serializer.dumps({"u": cleaned})


def read_unlock_token(token: str) -> set[str]:
    if not token:
        return set()
    try:
        data: dict[str, Any] = _unlock_serializer.loads(
            token, max_age=settings.folder_unlock_minutes * 60
        )
    except (BadSignature, SignatureExpired):
        return set()
    u = data.get("u") or []
    return {str(x) for x in u}


# ----------------------------------------------------------------------
# Tokens / slugs / safe filenames
# ----------------------------------------------------------------------
def generate_share_token() -> str:
    """Long unguessable token used in public share URLs."""
    return secrets.token_urlsafe(24)


def generate_uid() -> str:
    """Short, human-readable, URL-safe identifier shown in the admin UI.

    Long enough that collisions are negligible at this scale (8 url-safe
    chars => ~48 bits of entropy) but short enough to glance at.
    """
    return secrets.token_urlsafe(8).rstrip("-_")[:10]


_slug_re = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int = 80) -> str:
    if not value:
        return secrets.token_urlsafe(6).lower()
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = _slug_re.sub("-", value.lower()).strip("-")
    value = value[:max_length].strip("-")
    return value or secrets.token_urlsafe(6).lower()


def safe_storage_filename(original_filename: str) -> str:
    suffix = ""
    if "." in original_filename:
        suffix = original_filename.rsplit(".", 1)[-1].lower()
    if suffix not in {"html", "htm"}:
        suffix = "html"
    return f"{uuid.uuid4().hex}.{suffix}"
