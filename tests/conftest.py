"""Test configuration and fixtures.

This file is intentionally the ONLY place that does test setup. All
test cases interact with the application strictly via HTTP at the API
boundary (using FastAPI's ``TestClient`` which speaks ASGI to the live
app and exercises every middleware: security headers, rate limiter,
cookie signing, etc.).

A few conventions
-----------------
1. Every test gets a brand-new SQLite database file and an empty decks
   directory (``reset_state`` autouse fixture). No state leaks between
   tests.
2. The slowapi rate-limiter is reset between tests so its counters
   don't bleed across tests.
3. The admin user lives in ``.env`` (in tests we set the relevant env
   vars before importing ``app``). There is no DB seeding for the
   admin – a real login POST establishes the admin session. All test
   assertions are HTTP only.

How to extend
-------------
* Use the ``client`` fixture for anonymous traffic.
* Use the ``admin_client`` fixture for traffic from a logged-in admin.
* Use the helpers (``create_folder``, ``upload_deck``, etc.) so the
  tests stay readable.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest

# ---------------------------------------------------------------------------
# 1. Configure environment BEFORE importing anything from `app`.
#    Settings is cached via lru_cache, so we must set env vars first.
# ---------------------------------------------------------------------------
_TEST_TMP = Path(tempfile.mkdtemp(prefix="html_decks_test_"))

os.environ["APP_ENV"] = "development"  # keeps /admin/docs available, etc.
os.environ["SECRET_KEY"] = "test-secret-key-do-not-use-in-prod-" + "x" * 40
os.environ["COOKIE_SECURE"] = "0"
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "test-admin-password-1234"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_TMP}/test.sqlite"
os.environ["DECKS_DIR"] = str(_TEST_TMP / "decks")
os.environ["MAX_UPLOAD_MB"] = "1"  # small cap so the size test is cheap
os.environ["APP_BASE_URL"] = "http://testserver"
os.environ["ADMIN_SESSION_MINUTES"] = "60"
os.environ["FOLDER_UNLOCK_MINUTES"] = "60"
# GA off by default so injection tests can opt in by monkeypatching.
os.environ["GA_MEASUREMENT_ID"] = ""
os.environ["GA_PROPERTY_ID"] = ""
os.environ["GA_CREDENTIALS_FILE"] = ""
os.environ["GA_OAUTH_CLIENT_ID"] = ""
os.environ["GA_OAUTH_CLIENT_SECRET"] = ""
os.environ["GA_OAUTH_TOKEN_FILE"] = str(_TEST_TMP / "ga_oauth_token.json")

# Note: pydantic-settings gives env vars higher priority than the
# local .env file, so the values above always win even if a developer
# has a stale .env in their working tree.

# Now safe to import the application.
from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.rate_limit import limiter  # noqa: E402


# ---------------------------------------------------------------------------
# 2. Test config – constants and small helpers shared by every test file.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TestConfig:
    """Common test inputs. Override values by subclassing if needed."""

    base_url: str = "http://testserver"
    admin_username: str = "admin"
    admin_password: str = "test-admin-password-1234"
    other_username: str = "ghost-user-does-not-exist"
    sample_deck_name: str = "Welcome Deck"
    sample_html: bytes = (
        b"<!doctype html><html><head><title>t</title></head>"
        b"<body><h1>Hello deck</h1></body></html>"
    )
    replacement_html: bytes = (
        b"<!doctype html><html><body><h1>Replacement</h1></body></html>"
    )
    folder_password: str = "let-me-in"
    weak_password: str = "no"  # below 4-char minimum
    # The MAX_UPLOAD_MB env above is set to 1, so anything > 1 MiB must fail.
    over_limit_blob: bytes = b"<html>" + (b"x" * (2 * 1024 * 1024)) + b"</html>"


CONFIG = TestConfig()


# ---------------------------------------------------------------------------
# 3. Per-test isolation: fresh DB + fresh decks dir + fresh rate-limiter.
# ---------------------------------------------------------------------------
def _reset_rate_limiter() -> None:
    """slowapi keeps in-memory counters; clear them between tests."""
    storage = getattr(limiter, "_storage", None)
    if storage is None:
        return
    for fn in ("reset", "clear"):
        if hasattr(storage, fn):
            try:
                getattr(storage, fn)()
                return
            except Exception:  # pragma: no cover - defensive
                pass


@pytest.fixture(autouse=True)
def _reset_state() -> Iterator[None]:
    """Drop+recreate tables, wipe decks dir, reset limiter, and reset
    the cached Settings instance so env-var monkeypatching from the
    previous test cannot leak into the next."""
    get_settings.cache_clear()

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    decks_dir = get_settings().decks_path
    if decks_dir.exists():
        for child in decks_dir.iterdir():
            if child.is_file():
                child.unlink()
            elif child.is_dir():
                shutil.rmtree(child, ignore_errors=True)

    _reset_rate_limiter()
    yield
    # Final cleanup: clear cache again so the NEXT test starts clean
    # even if this test mutated env without restoring it.
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 4. Common fixtures: anonymous client, admin client, seed admin row.
# ---------------------------------------------------------------------------
@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """HTTP client for anonymous traffic. Goes through full ASGI stack."""
    with TestClient(app, base_url=CONFIG.base_url) as c:
        yield c


@pytest.fixture
def admin_client(client: TestClient) -> TestClient:
    """HTTP client that's already logged in as the admin (env-based)."""
    resp = client.post(
        "/admin/login",
        data={
            "username": CONFIG.admin_username,
            "password": CONFIG.admin_password,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, (
        f"login fixture failed: {resp.status_code} {resp.text}"
    )
    # TestClient now carries the admin cookie in its session.
    return client


# ---------------------------------------------------------------------------
# 5. Helpers used by the test cases. Pure HTTP – no DB introspection.
# ---------------------------------------------------------------------------
_ID_FROM_LOCATION = re.compile(r"/admin/folders/(\d+)$")
_SHARE_TOKEN_RE = re.compile(r"/s/([A-Za-z0-9_\-]+)/")


def parse_folder_id_from_location(location: str) -> int:
    m = _ID_FROM_LOCATION.search(location)
    assert m, f"could not parse folder id from Location header: {location!r}"
    return int(m.group(1))


def create_folder(
    admin_client: TestClient,
    name: str,
    *,
    purpose: str | None = None,
) -> int:
    """POST a new folder via the admin API; return its id."""
    data: dict[str, str] = {"name": name}
    if purpose is not None:
        data["purpose"] = purpose
    resp = admin_client.post(
        "/admin/folders", data=data, follow_redirects=False
    )
    assert resp.status_code == 303, resp.text
    return parse_folder_id_from_location(resp.headers["location"])


def upload_deck(
    admin_client: TestClient,
    folder_id: int,
    name: str,
    html_bytes: bytes,
    *,
    filename: str = "deck.html",
    content_type: str = "text/html",
) -> None:
    """Upload an HTML deck into a folder via the admin API."""
    resp = admin_client.post(
        f"/admin/folders/{folder_id}/decks",
        data={"name": name},
        files={"file": (filename, html_bytes, content_type)},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text


# ----------------------------------------------------------------------
# Share-link helpers (the sharing model is now: 1 folder -> N share
# links, each with its own optional password and purpose).
# ----------------------------------------------------------------------
def create_share_link(
    admin_client: TestClient,
    folder_id: int,
    *,
    has_password: bool = False,
    password: str | None = None,
    purpose: str | None = None,
    expect_status: int = 303,
) -> "TestClient.response_class | None":  # type: ignore[name-defined]
    """POST a new share link. Returns the raw response so callers can
    assert on redirects / error codes."""
    data: dict[str, str] = {}
    if has_password:
        data["has_password"] = "on"
    if password is not None:
        data["password"] = password
    if purpose is not None:
        data["purpose"] = purpose
    resp = admin_client.post(
        f"/admin/folders/{folder_id}/links",
        data=data,
        follow_redirects=False,
    )
    assert resp.status_code == expect_status, (
        f"create_share_link expected {expect_status}, got {resp.status_code}: {resp.text}"
    )
    return resp


_LINK_ROW_RE = re.compile(
    r"<code>(?P<uid>[A-Za-z0-9_\-]{4,})</code>\s*</td>\s*"
    r"<td><code class=\"link\">[^<]*?/s/(?P<token>[A-Za-z0-9_\-]+)/",
    re.DOTALL,
)


def list_share_links(admin_client: TestClient, folder_id: int) -> list[dict]:
    """Read share-link rows off the admin folder page.

    Returns a list of dicts: ``{"uid": str, "token": str}``, in the
    order they appear on the page.
    """
    resp = admin_client.get(f"/admin/folders/{folder_id}")
    assert resp.status_code == 200, resp.text
    links: list[dict] = []
    for m in _LINK_ROW_RE.finditer(resp.text):
        links.append({"uid": m.group("uid"), "token": m.group("token")})
    return links


def first_share_token(admin_client: TestClient, folder_id: int) -> str:
    links = list_share_links(admin_client, folder_id)
    assert links, "no share links visible on admin folder page"
    return links[0]["token"]


_SHARE_LINK_ID_RE = re.compile(r"/admin/links/(\d+)/")


def link_db_ids(admin_client: TestClient, folder_id: int) -> list[int]:
    """Parse all ``/admin/links/{id}/...`` URLs off the page."""
    resp = admin_client.get(f"/admin/folders/{folder_id}")
    assert resp.status_code == 200, resp.text
    seen: list[int] = []
    for m in _SHARE_LINK_ID_RE.finditer(resp.text):
        i = int(m.group(1))
        if i not in seen:
            seen.append(i)
    return seen


def deck_slug_of(admin_client: TestClient, folder_id: int, deck_name: str) -> str:
    """Best-effort slug parse: read the admin folder page and find the deck row.

    The admin folder page renders ``<code>{slug}</code>`` in a column on
    the deck row. We anchor on the deck row's ``<strong>name</strong>``.
    """
    resp = admin_client.get(f"/admin/folders/{folder_id}")
    assert resp.status_code == 200
    pattern = (
        r"<strong>"
        + re.escape(deck_name)
        + r"</strong>.*?<code>([A-Za-z0-9_\-]+)</code>"
    )
    m = re.search(pattern, resp.text, re.DOTALL)
    assert m, f"could not find slug for deck {deck_name!r} in folder page"
    return m.group(1)


# Convenience: create the simplest possible share link (no password)
# and return the public token. Wraps the two-step flow.
def share_folder(
    admin_client: TestClient,
    folder_id: int,
    *,
    password: str | None = None,
    purpose: str | None = None,
) -> str:
    create_share_link(
        admin_client,
        folder_id,
        has_password=password is not None,
        password=password,
        purpose=purpose,
    )
    return first_share_token(admin_client, folder_id)
