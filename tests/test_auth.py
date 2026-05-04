"""Admin authentication: login form, success path, error paths,
logout, and that admin-only resources are gated."""

from __future__ import annotations

from tests.conftest import CONFIG


def test_login_form_renders(client):
    resp = client.get("/admin/login")
    assert resp.status_code == 200
    assert "Admin sign in" in resp.text
    assert 'name="username"' in resp.text
    assert 'name="password"' in resp.text


def test_login_success_sets_signed_session_cookie(client):
    resp = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": CONFIG.admin_password},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"

    # Cookie present + has the security flags we promise in production.
    raw_cookie = resp.headers.get("set-cookie", "")
    assert "hd_admin=" in raw_cookie
    assert "HttpOnly" in raw_cookie
    assert "samesite=lax" in raw_cookie.lower()
    assert "Path=/" in raw_cookie


def test_login_with_wrong_password_returns_401(client):
    resp = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": "definitely-wrong"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    assert "Invalid username or password" in resp.text


def test_login_with_unknown_user_returns_same_error_as_wrong_password(client):
    """We must NOT leak whether the username exists."""
    r_wrong_pwd = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": "definitely-wrong"},
        follow_redirects=False,
    )
    r_unknown = client.post(
        "/admin/login",
        data={"username": CONFIG.other_username, "password": "definitely-wrong"},
        follow_redirects=False,
    )
    assert r_wrong_pwd.status_code == r_unknown.status_code == 401
    assert "Invalid username or password" in r_wrong_pwd.text
    assert "Invalid username or password" in r_unknown.text


def test_login_missing_fields_is_unprocessable(client):
    resp = client.post("/admin/login", data={"username": "admin"})
    # FastAPI returns 422 for missing required form fields.
    assert resp.status_code == 422


def test_logout_clears_admin_cookie(admin_client):
    resp = admin_client.post("/admin/logout", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"
    raw_cookie = resp.headers.get("set-cookie", "")
    # Either the cookie value is empty or Max-Age is 0 — both are valid clears.
    assert "hd_admin=" in raw_cookie
    assert ('Max-Age=0' in raw_cookie) or ('hd_admin=""' in raw_cookie) or ('hd_admin=;' in raw_cookie)

    # And the next admin request should bounce back to /admin/login.
    follow = admin_client.get("/admin", follow_redirects=False)
    assert follow.status_code == 303
    assert follow.headers["location"] == "/admin/login"


def test_admin_dashboard_redirects_to_login_when_unauth(client):
    resp = client.get("/admin", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"


def test_admin_write_endpoint_returns_401_when_unauth(client):
    """JSON-style POSTs use 401 (not redirect) so API consumers can react."""
    resp = client.post(
        "/admin/folders", data={"name": "x"}, follow_redirects=False
    )
    assert resp.status_code == 401


def test_admin_can_view_dashboard_when_logged_in(admin_client):
    resp = admin_client.get("/admin")
    assert resp.status_code == 200
    assert "Folders" in resp.text
    assert "Sign out" in resp.text


def test_rotating_admin_password_invalidates_existing_session(client, monkeypatch):
    """Change ADMIN_PASSWORD in .env, restart the app, and every old
    admin cookie should die (its fingerprint stops matching)."""
    # Log in with the original password.
    r1 = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": CONFIG.admin_password},
        follow_redirects=False,
    )
    assert r1.status_code == 303
    assert client.get("/admin", follow_redirects=False).status_code == 200

    # Operator rotates the admin password and "restarts" the app.
    monkeypatch.setenv("ADMIN_PASSWORD", "completely-different-password-9999")
    from app.config import get_settings as _gs
    _gs.cache_clear()

    # The cookie issued under the OLD password no longer authenticates.
    bounced = client.get("/admin", follow_redirects=False)
    assert bounced.status_code == 303
    assert bounced.headers["location"] == "/admin/login"

    # And the OLD password no longer logs in.
    r_old = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": CONFIG.admin_password},
        follow_redirects=False,
    )
    assert r_old.status_code == 401

    # The NEW password works.
    r_new = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": "completely-different-password-9999"},
        follow_redirects=False,
    )
    assert r_new.status_code == 303
    assert client.get("/admin", follow_redirects=False).status_code == 200


def test_login_with_placeholder_password_is_refused(client, monkeypatch):
    """If ADMIN_PASSWORD is left at the example placeholder, the app
    must NOT authenticate even when the user submits that exact value."""
    monkeypatch.setenv("ADMIN_PASSWORD", "change-me-on-first-run")
    from app.config import get_settings as _gs
    _gs.cache_clear()

    resp = client.post(
        "/admin/login",
        data={"username": CONFIG.admin_username, "password": "change-me-on-first-run"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
