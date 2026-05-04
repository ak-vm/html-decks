"""Non-functional + security tests at the API boundary.

Covers:
* Rate limiting on login + unlock endpoints
* Open-redirect defence on the unlock ?next= parameter
* Path-traversal defence on the public deck route
* Cookie scoping (admin cookie path = /, unlock cookie path = /s)
* Concurrent reads against the WAL-mode SQLite backend
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from tests.conftest import (
    CONFIG,
    create_folder,
    deck_slug_of,
    set_share,
    share_token_of,
    upload_deck,
)


# ============================ rate limiting ============================

def test_login_endpoint_is_rate_limited(client):
    """Per-IP limit is 10/minute on /admin/login. The 11th attempt
    (still with wrong creds) should be 429, not 401."""
    last_status = None
    for _ in range(10):
        resp = client.post(
            "/admin/login",
            data={"username": CONFIG.admin_username, "password": "nope"},
            follow_redirects=False,
        )
        last_status = resp.status_code
        if last_status == 429:
            break
    # First few are definitely 401 …
    assert last_status in (401, 429)

    final = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": "nope"},
        follow_redirects=False,
    )
    assert final.status_code == 429


def test_unlock_endpoint_is_rate_limited(admin_client, client):
    """Same 10/minute cap on /s/<token>/unlock so brute force is slow."""
    fid = create_folder(admin_client, "RateLimited")
    upload_deck(admin_client, fid, "deck-rl", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True, has_password=True, password=CONFIG.folder_password)
    token = share_token_of(admin_client, fid)

    statuses: list[int] = []
    for _ in range(11):
        r = client.post(
            f"/s/{token}/unlock",
            data={"password": "wrong"},
            follow_redirects=False,
        )
        statuses.append(r.status_code)

    assert 429 in statuses, statuses


# ============================ open-redirect defence ============================

def test_unlock_next_param_cannot_redirect_off_share_namespace(admin_client, client):
    """Submitting next=https://evil.example.com should be ignored;
    we redirect to the safe folder index instead."""
    fid = create_folder(admin_client, "OpenRedirect")
    upload_deck(admin_client, fid, "deck-or", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True, has_password=True, password=CONFIG.folder_password)
    token = share_token_of(admin_client, fid)

    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password, "next": "https://evil.example.com/x"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


def test_unlock_next_param_cannot_redirect_to_other_share(admin_client, client):
    """next=/s/<other-token>/foo should also be rejected (must start
    with the current share's prefix)."""
    fid = create_folder(admin_client, "Cross-share")
    upload_deck(admin_client, fid, "deck-cs", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True, has_password=True, password=CONFIG.folder_password)
    token = share_token_of(admin_client, fid)

    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password, "next": "/s/some-other-token/secret"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


# ============================ path traversal ============================

def test_deck_slug_with_traversal_chars_returns_404(admin_client, client):
    """Slugs are restricted ASCII; a traversal-looking slug must 404,
    not serve any file."""
    fid = create_folder(admin_client, "Traversal")
    upload_deck(admin_client, fid, "safe-deck", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True)
    token = share_token_of(admin_client, fid)

    # Path traversal attempt within the share namespace.
    # Note: TestClient/httpx will normalise some of these so we test
    # the cases the router actually sees.
    for evil in [
        "..%2F..%2Fetc%2Fpasswd",
        "..-..-..",
        "deck%00.html",
    ]:
        resp = client.get(f"/s/{token}/{evil}")
        assert resp.status_code == 404, (evil, resp.status_code)


# ============================ cookie scoping ============================

def test_admin_cookie_path_is_root(client):
    resp = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": CONFIG.admin_password},
        follow_redirects=False,
    )
    set_cookie = resp.headers.get("set-cookie", "")
    assert "Path=/" in set_cookie
    # And NOT scoped to /admin only — admin checks happen on /admin/...
    # but the cookie is path=/ so logout / static work too.
    assert "Path=/s" not in set_cookie


def test_unlock_cookie_path_is_share_namespace(admin_client, client):
    _fid = create_folder(admin_client, "Scope")
    upload_deck(admin_client, _fid, "deck-sc", CONFIG.sample_html)
    set_share(admin_client, _fid, is_shared=True, has_password=True, password=CONFIG.folder_password)
    token = share_token_of(admin_client, _fid)

    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password},
        follow_redirects=False,
    )
    set_cookie = resp.headers.get("set-cookie", "")
    assert "hd_unlock=" in set_cookie
    assert "Path=/s" in set_cookie


# ============================ concurrent reads (NFR / WAL) ============================

def test_concurrent_public_reads_do_not_deadlock(admin_client):
    """The user asked for a local DB that's safe for multi-threaded
    access. SQLite is in WAL mode, so many concurrent readers should
    succeed. We exercise the public read path from many threads."""
    fid = create_folder(admin_client, "Concurrent")
    upload_deck(admin_client, fid, "deck-c", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True)
    token = share_token_of(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "deck-c")

    # Each worker uses its own TestClient instance to avoid sharing
    # the underlying httpx state across threads.
    from fastapi.testclient import TestClient
    from app.main import app

    def hit(_i: int) -> int:
        with TestClient(app, base_url=CONFIG.base_url) as c:
            r = c.get(f"/s/{token}/{slug}")
            return r.status_code

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(hit, range(40)))

    assert all(s == 200 for s in results), results
