"""Non-functional + security tests at the API boundary.

Covers:
* Rate limiting on login + unlock endpoints
* Open-redirect defence on the unlock ?next= parameter
* Path-traversal defence on the public deck route
* Cookie scoping (admin cookie path = /, unlock cookie path = /s)
* Concurrent reads against the WAL-mode SQLite backend
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from tests.conftest import (
    CONFIG,
    create_folder,
    deck_slug_of,
    share_folder,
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
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)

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
    fid = create_folder(admin_client, "OpenRedirect")
    upload_deck(admin_client, fid, "deck-or", CONFIG.sample_html)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)

    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password, "next": "https://evil.example.com/x"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


def test_unlock_next_param_cannot_redirect_to_other_share(admin_client, client):
    fid = create_folder(admin_client, "Cross-share")
    upload_deck(admin_client, fid, "deck-cs", CONFIG.sample_html)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)

    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password, "next": "/s/some-other-token/secret"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


# ============================ path traversal ============================

def test_deck_slug_with_traversal_chars_returns_404(admin_client, client):
    fid = create_folder(admin_client, "Traversal")
    upload_deck(admin_client, fid, "safe-deck", CONFIG.sample_html)
    token = share_folder(admin_client, fid)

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
    assert "Path=/s" not in set_cookie


def test_unlock_cookie_path_is_share_namespace(admin_client, client):
    fid = create_folder(admin_client, "Scope")
    upload_deck(admin_client, fid, "deck-sc", CONFIG.sample_html)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)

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
    fid = create_folder(admin_client, "Concurrent")
    upload_deck(admin_client, fid, "deck-c", CONFIG.sample_html)
    token = share_folder(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "deck-c")

    from fastapi.testclient import TestClient
    from app.main import app

    def hit(_i: int) -> int:
        with TestClient(app, base_url=CONFIG.base_url) as c:
            r = c.get(f"/s/{token}/{slug}")
            return r.status_code

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(hit, range(40)))

    assert all(s == 200 for s in results), results
