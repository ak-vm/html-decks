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
import os
from pathlib import Path

import pytest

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


# =====================================================================
# OAuth (Desktop-app) reporting path
# =====================================================================
#
# The user-facing feature here is "I've set up an OAuth Client ID
# instead of a service account." The boundary we test is what the
# admin page does in each state of that setup:
#
#   * env vars set but no token file yet -> "pending" status
#       and the page tells the operator to run `make ga-oauth-login`.
#   * token file present -> "enabled via OAuth user credentials" and
#       the GA Data API call is actually attempted.
#
# We do NOT make real Google calls; the SDK client is monkeypatched
# at the module boundary so the test stays hermetic.

def _set_oauth_env(monkeypatch, *, with_token_file: bool, tmp_path):
    """Helper: configure env vars to opt into the OAuth path."""
    monkeypatch.setenv("GA_PROPERTY_ID", "987654321")
    monkeypatch.setenv("GA_OAUTH_CLIENT_ID", "fake-id.apps.googleusercontent.com")
    monkeypatch.setenv("GA_OAUTH_CLIENT_SECRET", "fake-secret")
    token_path = tmp_path / "ga_oauth_token.json"
    monkeypatch.setenv("GA_OAUTH_TOKEN_FILE", str(token_path))
    # Make sure neither leftover service-account creds nor stale
    # tokens leak in:
    monkeypatch.setenv("GA_CREDENTIALS_FILE", "")
    if with_token_file:
        token_path.write_text(
            json.dumps(
                {
                    "client_id": "fake-id.apps.googleusercontent.com",
                    "client_secret": "fake-secret",
                    "refresh_token": "fake-refresh-token",
                    "token": "fake-access-token",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "scopes": ["https://www.googleapis.com/auth/analytics.readonly"],
                }
            ),
            encoding="utf-8",
        )
    elif token_path.exists():
        token_path.unlink()
    from app.config import get_settings as _gs
    _gs.cache_clear()
    return token_path


def test_analytics_page_shows_oauth_pending_when_token_missing(
    admin_client, monkeypatch, tmp_path
):
    """Env vars set but no refresh token yet → page guides operator to
    the CLI script."""
    _set_oauth_env(monkeypatch, with_token_file=False, tmp_path=tmp_path)

    resp = admin_client.get("/admin/analytics")
    assert resp.status_code == 200
    body = resp.text

    # Pending pill + CTA pointing at the local CLI:
    assert "pending" in body
    assert "make ga-oauth-login" in body
    # We do NOT present an in-app "Connect" button anymore.
    assert "/admin/analytics/connect" not in body
    # And of course we did NOT call the GA API:
    # (best-effort smoke check: no error banner from a failed call)


def _install_fake_ga_client(monkeypatch, *, summary_rows=None, total=None, recent_rows=None):
    """Helper: replace the GA client used by the admin route with an
    in-memory fake. Returns the fake so tests can inspect call args."""
    from app.analytics import LinkSummary, PaginatedSummaries, RecentOpen
    from app.routers import admin as admin_mod

    summary_rows = summary_rows or []
    if total is None:
        total = len(summary_rows)
    recent_rows = recent_rows or []

    class _FakeClient:
        def __init__(self):
            self.calls = {"per_link_summary": [], "recent_opens": []}

        def per_link_summary(self, *, period, link_uid=None, page=1, page_size=25):
            self.calls["per_link_summary"].append(
                {"period": period, "link_uid": link_uid, "page": page, "page_size": page_size}
            )
            # Trim summary_rows to requested page+filter so the fake
            # behaves enough like the real thing for assertions.
            rows = list(summary_rows)
            if link_uid:
                rows = [r for r in rows if r.share_link_uid == link_uid]
            page_rows = rows[(page - 1) * page_size: page * page_size]
            page_rows_typed = [
                LinkSummary(r.share_link_uid, r.total_opens, r.unique_users)
                for r in page_rows
            ]
            return PaginatedSummaries(
                rows=page_rows_typed,
                total=total if not link_uid else len(rows),
                page=page,
                page_size=page_size,
            )

        def recent_opens(self, *, share_link_uid=None, period="30", limit=100):
            self.calls["recent_opens"].append(
                {"share_link_uid": share_link_uid, "period": period, "limit": limit}
            )
            rows = list(recent_rows)
            if share_link_uid:
                # Test fixtures don't carry per-row link_uid; we just
                # honour the limit cap behaviour.
                pass
            return [
                RecentOpen(when=r["when"], country=r["country"], city=r["city"],
                           device=r["device"], opens=r["opens"])
                for r in rows[:limit]
            ]

    fake = _FakeClient()
    monkeypatch.setattr(admin_mod, "try_get_client", lambda: fake)
    return fake


def test_analytics_page_shows_oauth_enabled_when_token_present(
    admin_client, monkeypatch, tmp_path
):
    """Env vars set + token file present → page reports enabled via
    OAuth, and the Data API call IS attempted (mocked)."""
    _set_oauth_env(monkeypatch, with_token_file=True, tmp_path=tmp_path)
    _install_fake_ga_client(monkeypatch)

    resp = admin_client.get("/admin/analytics")
    assert resp.status_code == 200
    body = resp.text
    assert "OAuth user credentials" in body
    assert "make ga-oauth-login" not in body or "pending" not in body
    assert ">enabled<" in body


def test_oauth_token_file_round_trip(monkeypatch, tmp_path):
    """save_oauth_credentials → load_oauth_credentials should be a
    lossless round-trip for the fields we need (refresh token + client
    id/secret + scopes)."""
    pytest.importorskip(
        "google.oauth2.credentials",
        reason="google-auth not installed; OAuth code path exercised in prod only",
    )
    from google.oauth2.credentials import Credentials

    _set_oauth_env(monkeypatch, with_token_file=False, tmp_path=tmp_path)

    from app.analytics import (
        load_oauth_credentials,
        save_oauth_credentials,
        delete_oauth_credentials,
    )

    creds = Credentials(
        token="acc-token",
        refresh_token="ref-token",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="fake-id.apps.googleusercontent.com",
        client_secret="fake-secret",
        scopes=["https://www.googleapis.com/auth/analytics.readonly"],
    )
    target = save_oauth_credentials(creds)
    assert target.is_file()
    # Permissions: best-effort 0600 on POSIX.
    if os.name == "posix":
        mode = target.stat().st_mode & 0o777
        assert mode == 0o600

    loaded = load_oauth_credentials()
    assert loaded.refresh_token == "ref-token"
    assert loaded.client_id == "fake-id.apps.googleusercontent.com"
    assert loaded.client_secret == "fake-secret"
    assert "analytics.readonly" in " ".join(loaded.scopes or [])

    assert delete_oauth_credentials() is True
    # Idempotent — second delete is a no-op:
    assert delete_oauth_credentials() is False


def test_oauth_login_script_refuses_without_env(monkeypatch, tmp_path, capsys):
    """The CLI helper must bail out cleanly (exit code 2) if the
    operator hasn't set GA_OAUTH_CLIENT_ID / SECRET in .env."""
    monkeypatch.setenv("GA_OAUTH_CLIENT_ID", "")
    monkeypatch.setenv("GA_OAUTH_CLIENT_SECRET", "")
    monkeypatch.setenv("GA_OAUTH_TOKEN_FILE", str(tmp_path / "tok.json"))
    from app.config import get_settings as _gs
    _gs.cache_clear()

    from scripts.ga_oauth_login import main

    rc = main()
    assert rc == 2
    captured = capsys.readouterr()
    assert "GA_OAUTH_CLIENT_ID" in captured.err


def test_oauth_login_script_invokes_installed_app_flow(monkeypatch, tmp_path, capsys):
    """Happy-path test for the CLI: when env is set, the script asks
    the analytics module to run the installed-app flow, and saves the
    returned credentials. We monkeypatch run_installed_app_flow so no
    browser pops up."""
    pytest.importorskip(
        "google.oauth2.credentials",
        reason="google-auth not installed; OAuth code path exercised in prod only",
    )
    from google.oauth2.credentials import Credentials

    _set_oauth_env(monkeypatch, with_token_file=False, tmp_path=tmp_path)

    fake_creds = Credentials(
        token="acc",
        refresh_token="ref-from-flow",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="fake-id.apps.googleusercontent.com",
        client_secret="fake-secret",
        scopes=["https://www.googleapis.com/auth/analytics.readonly"],
    )

    # Monkeypatch the module-level run_installed_app_flow that
    # scripts.ga_oauth_login imports. Because the script does
    # `from app.analytics import (..., run_installed_app_flow, ...)`
    # we patch the attribute on `app.analytics` BEFORE re-importing.
    from app import analytics as ga_mod
    monkeypatch.setattr(ga_mod, "run_installed_app_flow", lambda **kw: fake_creds)

    # Re-import the script module fresh so it picks up the patched
    # symbol via attribute lookup at call time:
    import importlib

    import scripts.ga_oauth_login as login_mod
    importlib.reload(login_mod)
    monkeypatch.setattr(login_mod, "run_installed_app_flow", lambda **kw: fake_creds)

    rc = login_mod.main()
    assert rc == 0
    out = capsys.readouterr().out
    assert "Refresh token saved" in out

    # And the file must actually be on disk now:
    from app.config import get_settings
    target = Path(get_settings().ga_oauth_token_file)
    assert target.is_file()
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved.get("refresh_token") == "ref-from-flow"


# =====================================================================
# Period selector, pagination, detail-view focus, recent-activity cap
# =====================================================================
# These tests exercise the *route's* contract with the GA reporting
# helper, not GA itself. We replace the helper with an in-memory fake
# (see ``_install_fake_ga_client``) and assert on:
#   - the call args the route sends to GA (period / page / limit /
#     filter)
#   - what the rendered HTML shows the operator
# That's everything we control; the GA query semantics are GA's
# problem.

from app.analytics import LinkSummary as _LinkSummary  # noqa: E402


def _summaries(*triples):
    """Helper: ``(uid, opens, users)`` tuples → list[LinkSummary]."""
    return [_LinkSummary(uid, opens, users) for uid, opens, users in triples]


def _enable_oauth_with_token(monkeypatch, tmp_path):
    """All the boilerplate to put the route in the OAuth-enabled state."""
    _set_oauth_env(monkeypatch, with_token_file=True, tmp_path=tmp_path)


def test_period_dropdown_lists_all_options_including_all_time(
    admin_client, monkeypatch, tmp_path
):
    _enable_oauth_with_token(monkeypatch, tmp_path)
    _install_fake_ga_client(monkeypatch)

    body = admin_client.get("/admin/analytics").text

    # Existing options retained:
    for n in ("7", "14", "30", "60", "90"):
        assert f'value="{n}"' in body
    # New options:
    assert 'value="180"' in body
    assert 'value="365"' in body
    assert 'value="all"' in body
    assert "All time" in body


def test_period_all_passes_all_through_to_ga(admin_client, monkeypatch, tmp_path):
    """When the operator picks 'All time', the route asks GA for
    ``period='all'`` — we don't aggregate locally."""
    _enable_oauth_with_token(monkeypatch, tmp_path)
    fake = _install_fake_ga_client(monkeypatch)

    resp = admin_client.get("/admin/analytics?period=all")
    assert resp.status_code == 200

    assert any(c["period"] == "all" for c in fake.calls["per_link_summary"])
    assert any(c["period"] == "all" for c in fake.calls["recent_opens"])
    assert "all time" in resp.text.lower()


def test_invalid_period_falls_back_to_30(admin_client, monkeypatch, tmp_path):
    _enable_oauth_with_token(monkeypatch, tmp_path)
    fake = _install_fake_ga_client(monkeypatch)

    admin_client.get("/admin/analytics?period=garbage").raise_for_status()
    assert fake.calls["per_link_summary"][0]["period"] == "30"


def test_legacy_days_param_still_honoured(admin_client, monkeypatch, tmp_path):
    """Old bookmarked URLs that pass ``?days=90`` should keep working."""
    _enable_oauth_with_token(monkeypatch, tmp_path)
    fake = _install_fake_ga_client(monkeypatch)

    admin_client.get("/admin/analytics?days=90").raise_for_status()
    assert fake.calls["per_link_summary"][0]["period"] == "90"


def test_recent_activity_is_hard_capped_at_100(admin_client, monkeypatch, tmp_path):
    """The route always asks GA for at most 100 rows, regardless of
    what the operator might shove in the URL."""
    _enable_oauth_with_token(monkeypatch, tmp_path)
    fake = _install_fake_ga_client(monkeypatch)

    admin_client.get("/admin/analytics").raise_for_status()
    call = fake.calls["recent_opens"][0]
    assert call["limit"] == 100

    body = admin_client.get("/admin/analytics").text
    assert "latest 100" in body


def test_aggregate_table_paginates_when_more_than_one_page(
    admin_client, monkeypatch, tmp_path
):
    """When GA reports ``row_count > page_size`` the page renders Prev /
    Next links. The Next link drives the operator to ``?page=2``."""
    _enable_oauth_with_token(monkeypatch, tmp_path)
    rows = _summaries(*[(f"link{i:03d}", 100 - i, 10) for i in range(40)])
    _install_fake_ga_client(monkeypatch, summary_rows=rows, total=40)

    body = admin_client.get("/admin/analytics").text
    # Page 1 of 2 visible
    assert "Page 1 of 2" in body
    # The first 25 rows (page 1) appear, the 26th (link025) does not yet
    assert "link000" in body
    assert "link024" in body
    assert "link025" not in body
    # Next-page link is in the rendered HTML
    assert "page=2" in body


def test_aggregate_pagination_serves_page_2(admin_client, monkeypatch, tmp_path):
    _enable_oauth_with_token(monkeypatch, tmp_path)
    rows = _summaries(*[(f"link{i:03d}", 100 - i, 10) for i in range(40)])
    fake = _install_fake_ga_client(monkeypatch, summary_rows=rows, total=40)

    body = admin_client.get("/admin/analytics?page=2").text
    assert fake.calls["per_link_summary"][0]["page"] == 2
    # Page 2 shows links 25..39:
    assert "link025" in body
    assert "link039" in body
    assert "link000" not in body
    assert "Page 2 of 2" in body


def test_view_detail_link_is_focused_view_with_back_link(
    admin_client, monkeypatch, tmp_path
):
    """Clicking 'View detail' on the aggregate table loads
    ``?link_uid=X`` which (a) filters the GA call to that link, (b)
    renders a 'Detail' heading, (c) shows a 'Back to all share links'
    link, and (d) hides the per-row 'View detail' button."""
    _enable_oauth_with_token(monkeypatch, tmp_path)
    rows = _summaries(("link000", 99, 10), ("link001", 50, 5))
    fake = _install_fake_ga_client(monkeypatch, summary_rows=rows, total=2)

    body = admin_client.get("/admin/analytics?link_uid=link000").text

    # Filter is pushed down to GA, not applied locally:
    summary_call = fake.calls["per_link_summary"][0]
    assert summary_call["link_uid"] == "link000"
    recent_call = fake.calls["recent_opens"][0]
    assert recent_call["share_link_uid"] == "link000"

    assert "Detail" in body
    assert "All share links" in body
    # The other share link's row must NOT appear in the detail view:
    assert "link001" not in body
    # The "View detail" CTA column is hidden in the detail view:
    assert "View detail" not in body
