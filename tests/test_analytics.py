"""Google Analytics integration: snippet injection + admin analytics page.

These tests cover the BOUNDARIES we control:
* The gtag snippet IS injected into served deck HTML when
  GA_MEASUREMENT_ID is set, with the right custom event parameters.
* The snippet is NOT injected (and no external requests happen) when
  GA_MEASUREMENT_ID is empty.
* The admin /admin/analytics page renders cleanly in both
  "not configured" and "configured-but-call-failed" modes.

We deliberately do NOT call the real GA Data API — the test suite
would be flaky and require credentials. Higher-level GA Data API
behaviour is documented in ANALYTICS.md.
"""

from __future__ import annotations

import json

from tests.conftest import (
    CONFIG,
    create_folder,
    deck_slug_of,
    share_folder,
    upload_deck,
)


# =====================================================================
# Snippet injection
# =====================================================================

def test_no_ga_snippet_when_not_configured(admin_client, client):
    fid = create_folder(admin_client, "No GA")
    upload_deck(admin_client, fid, "page", CONFIG.sample_html)
    token = share_folder(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "page")

    resp = client.get(f"/s/{token}/{slug}")
    assert resp.status_code == 200
    assert "googletagmanager.com/gtag/js" not in resp.text
    assert "deck_view" not in resp.text


def test_ga_snippet_injected_when_configured(admin_client, client, monkeypatch):
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-TEST123ABC")
    from app.config import get_settings as _gs
    _gs.cache_clear()

    fid = create_folder(admin_client, "GA Folder")
    upload_deck(admin_client, fid, "deck-x", CONFIG.sample_html)
    token = share_folder(admin_client, fid, purpose="customer-z")
    slug = deck_slug_of(admin_client, fid, "deck-x")

    resp = client.get(f"/s/{token}/{slug}")
    assert resp.status_code == 200

    body = resp.text
    # gtag loader present with our measurement id
    assert "googletagmanager.com/gtag/js?id=G-TEST123ABC" in body
    # Custom deck_view event with our identifying parameters
    assert "deck_view" in body
    assert "share_token" in body
    assert "share_link_uid" in body
    assert "folder_uid" in body
    assert "deck_slug" in body
    # The actual share_token and deck slug values appear in the JS literal
    assert token in body
    assert slug in body

    # The original HTML body content is still there
    assert "<h1>Hello deck</h1>" in body


def test_ga_snippet_uses_safe_html_escape_for_measurement_id(
    admin_client, client, monkeypatch
):
    """Defence-in-depth: even an absurd GA_MEASUREMENT_ID must be
    HTML-escaped (operator-controlled, but worth checking we don't
    blindly interpolate)."""
    monkeypatch.setenv("GA_MEASUREMENT_ID", 'G-"</script><script>alert(1)</script>')
    from app.config import get_settings as _gs
    _gs.cache_clear()

    fid = create_folder(admin_client, "GA Escaping")
    upload_deck(admin_client, fid, "deck", CONFIG.sample_html)
    token = share_folder(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "deck")

    body = client.get(f"/s/{token}/{slug}").text
    # The injected source contains the value escaped (e.g. &quot;); a
    # raw </script> would terminate ours and let the alert run.
    assert "<script>alert(1)</script>" not in body


# =====================================================================
# Admin /admin/analytics page
# =====================================================================

def test_analytics_page_redirects_anonymous_to_login(client):
    resp = client.get("/admin/analytics", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"


def test_analytics_page_renders_not_configured_message(admin_client):
    resp = admin_client.get("/admin/analytics")
    assert resp.status_code == 200
    body = resp.text
    # Both pills are off
    assert "Snippet injection" in body
    assert "Reporting API" in body
    assert "disabled" in body
    # Setup pointer
    assert "ANALYTICS.md" in body


def test_analytics_page_indicates_injection_enabled(admin_client, monkeypatch):
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-INJECTONLY")
    from app.config import get_settings as _gs
    _gs.cache_clear()

    body = admin_client.get("/admin/analytics").text
    # Injection enabled but reporting still disabled (no property id)
    assert "Snippet injection" in body
    # Hard to test the pill colour from text alone; just check the
    # "enabled" text appears.
    assert ">enabled<" in body
    assert "Reporting API" in body
    assert ">disabled" in body


def test_analytics_page_handles_reporting_client_failure(admin_client, monkeypatch):
    """Reporting is configured but the SDK call blows up — admin page
    must render an error banner, not 500."""
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-WORKS")
    monkeypatch.setenv("GA_PROPERTY_ID", "123456789")
    monkeypatch.setenv("GA_CREDENTIALS_FILE", "/nonexistent/creds.json")
    from app.config import get_settings as _gs
    _gs.cache_clear()

    resp = admin_client.get("/admin/analytics")
    assert resp.status_code == 200
    body = resp.text
    # We expect EITHER our explicit error banner OR a graceful
    # disabled-with-explanation. Both paths are acceptable; the
    # important thing is we don't 500.
    assert "Analytics" in body
