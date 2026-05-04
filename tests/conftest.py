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


def create_folder(admin_client: TestClient, name: str) -> int:
    """POST a new folder via the admin API; return its id."""
    resp = admin_client.post(
        "/admin/folders", data={"name": name}, follow_redirects=False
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


def set_share(
    admin_client: TestClient,
    folder_id: int,
    *,
    is_shared: bool,
    has_password: bool = False,
    password: str | None = None,
) -> None:
    """Update sharing settings on a folder."""
    data: dict[str, str] = {}
    if is_shared:
        data["is_shared"] = "on"
    if has_password:
        data["has_password"] = "on"
    if password is not None:
        data["password"] = password
    resp = admin_client.post(
        f"/admin/folders/{folder_id}/share", data=data, follow_redirects=False
    )
    # 303 on success, 400 on validation error (the caller can assert that).
    assert resp.status_code in (303, 400), resp.text


def share_token_of(admin_client: TestClient, folder_id: int) -> str:
    """Read the public share token off the admin folder page (HTML)."""
    resp = admin_client.get(f"/admin/folders/{folder_id}")
    assert resp.status_code == 200
    m = _SHARE_TOKEN_RE.search(resp.text)
    assert m, "no share token visible on admin folder page"
    return m.group(1)


def deck_slug_of(admin_client: TestClient, folder_id: int, deck_name: str) -> str:
    """Best-effort slug parse: read the admin folder page and find the deck row.

    The admin folder page renders ``<code>{slug}</code>`` next to each deck.
    """
    resp = admin_client.get(f"/admin/folders/{folder_id}")
    assert resp.status_code == 200
    # Find rows where the deck name appears, then the closest <code>...</code>
    pattern = (
        r"<strong>"
        + re.escape(deck_name)
        + r"</strong>.*?<code>([A-Za-z0-9_\-]+)</code>"
    )
    m = re.search(pattern, resp.text, re.DOTALL)
    assert m, f"could not find slug for deck {deck_name!r} in folder page"
    return m.group(1)
