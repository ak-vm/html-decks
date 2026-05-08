"""Regression tests for the two reported bugs.

Bug 1 — Authentication bypass via browser forward navigation after
        logout (cached HTML page restored from history).
Bug 2 — Enabling "password protection" without entering a password
        navigates to a JSON error page instead of an inline message.
"""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
)


# =====================================================================
# Bug 1 — admin pages must NEVER be cached by the browser
# =====================================================================

NO_STORE_TOKENS = ("no-store", "no-cache")


def _assert_no_store(headers) -> None:
    cc = headers.get("cache-control", "").lower()
    assert all(tok in cc for tok in NO_STORE_TOKENS), (
        f"expected Cache-Control to forbid caching, got: {cc!r}"
    )


def test_admin_dashboard_sets_no_store(admin_client):
    resp = admin_client.get("/admin")
    assert resp.status_code == 200
    _assert_no_store(resp.headers)


def test_admin_login_page_sets_no_store(client):
    resp = client.get("/admin/login")
    assert resp.status_code == 200
    _assert_no_store(resp.headers)


def test_admin_folder_detail_sets_no_store(admin_client):
    fid = create_folder(admin_client, "no-store-test")
    resp = admin_client.get(f"/admin/folders/{fid}")
    assert resp.status_code == 200
    _assert_no_store(resp.headers)


def test_admin_response_after_logout_redirects_to_login_and_no_store(admin_client):
    """Bug 1 exercise: log in, log out, then re-request /admin. The
    response must be a redirect to /admin/login AND must carry
    Cache-Control: no-store so the browser never serves a stale
    authenticated page from its forward/back history."""
    # Log out
    out = admin_client.post("/admin/logout", follow_redirects=False)
    assert out.status_code == 303

    # The forward-navigation scenario in the browser is equivalent
    # server-side to re-requesting /admin without a valid cookie.
    resp = admin_client.get("/admin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"
    _assert_no_store(resp.headers)


def test_logout_response_itself_sets_no_store(admin_client):
    resp = admin_client.post("/admin/logout", follow_redirects=False)
    assert resp.status_code == 303
    _assert_no_store(resp.headers)


def test_public_endpoints_are_also_no_store(admin_client, client):
    """Bonus: public deck pages might also be cached after revoking,
    so we deny browser caching there too. Regression-protect that."""
    from tests.conftest import (
        share_folder,
        upload_deck,
        deck_slug_of,
    )
    fid = create_folder(admin_client, "Public NoStore")
    upload_deck(admin_client, fid, "page", CONFIG.sample_html)
    token = share_folder(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "page")
    r = client.get(f"/s/{token}/{slug}")
    assert r.status_code == 200
    _assert_no_store(r.headers)


# =====================================================================
# Bug 2 — invalid share form must redirect with inline error,
#          not return JSON detail.
# =====================================================================

def test_create_share_link_with_password_checked_but_blank_redirects_inline(admin_client):
    """Bug 2: ticking has_password without supplying a password
    historically returned a JSON 400 page. It must now redirect back
    to the folder detail page with ?error=password_required and
    render an inline message — never JSON."""
    fid = create_folder(admin_client, "Inline Validation")

    resp = admin_client.post(
        f"/admin/folders/{fid}/links",
        data={"has_password": "on"},   # password field omitted
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location == f"/admin/folders/{fid}?error=password_required"

    # And NOT a JSON error body
    assert "application/json" not in resp.headers.get("content-type", "")
    assert '{"detail"' not in resp.text

    # Following the redirect renders the folder page WITH the inline
    # error message (no JSON dump in sight).
    page = admin_client.get(location)
    assert page.status_code == 200
    assert "text/html" in page.headers.get("content-type", "").lower()
    assert "Please enter a password" in page.text
    assert '{"detail"' not in page.text


def test_create_share_link_password_too_short_redirects_inline(admin_client):
    """Same UX rule: a 3-char password should not get a JSON error."""
    fid = create_folder(admin_client, "Inline Validation 2")
    resp = admin_client.post(
        f"/admin/folders/{fid}/links",
        data={"has_password": "on", "password": "abc"},  # 3 chars
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == (
        f"/admin/folders/{fid}?error=password_too_short"
    )

    page = admin_client.get(resp.headers["location"]).text
    assert "at least 4 characters" in page.lower()


def test_create_share_link_with_valid_password_succeeds(admin_client):
    """Sanity: when the form is filled in correctly, no error fires."""
    fid = create_folder(admin_client, "Valid Form")
    resp = admin_client.post(
        f"/admin/folders/{fid}/links",
        data={"has_password": "on", "password": "good-password"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "?error=" not in resp.headers["location"]
