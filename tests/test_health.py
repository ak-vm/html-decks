"""Smoke tests for non-business endpoints + security-header NFR.

Operates strictly at the HTTP API boundary.
"""

from __future__ import annotations


# ----------------------------- business -----------------------------

def test_healthz_returns_ok(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_root_redirects_to_admin(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (303, 307)
    assert resp.headers["location"] == "/admin"


# ----------------------------- NFR ----------------------------------

EXPECTED_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "SAMEORIGIN",
    "referrer-policy": "strict-origin-when-cross-origin",
}


def test_security_headers_on_healthz(client):
    """Every response, even healthz, gets the hardened headers."""
    resp = client.get("/healthz")
    for header, expected in EXPECTED_HEADERS.items():
        assert resp.headers.get(header) == expected, (header, resp.headers)
    csp = resp.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'self'" in csp
    assert "permissions-policy" in resp.headers


def test_security_headers_on_login_page(client):
    resp = client.get("/admin/login")
    assert resp.status_code == 200
    for header, expected in EXPECTED_HEADERS.items():
        assert resp.headers.get(header) == expected


def test_unknown_route_returns_404(client):
    resp = client.get("/this/does/not/exist")
    assert resp.status_code == 404


def test_unknown_share_route_returns_404_html(client):
    """Share-namespace 404s use a generic HTML body so we don't leak
    whether a token ever existed."""
    resp = client.get("/s/definitely-not-a-token/")
    assert resp.status_code == 404
    assert "text/html" in resp.headers.get("content-type", "")
    assert "invalid" in resp.text.lower() or "not found" in resp.text.lower()
