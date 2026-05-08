"""Google Analytics 4 helpers.

Three responsibilities:

1. ``render_ga_snippet(...)`` – produce the ``<script>`` block we inject
   into served deck pages so the viewer's browser sends pageview events
   to GA4 with our custom event parameters (``share_token``,
   ``share_link_uid``, ``folder_uid``, ``deck_slug``).

2. OAuth-2.0 *installed-app* helpers – :func:`run_installed_app_flow`,
   :func:`save_oauth_credentials`, :func:`load_oauth_credentials`,
   :func:`delete_oauth_credentials`. We use the OAuth path when the
   GA4 property won't accept a service-account email (common on
   personal-Google-Account properties; the property owner can only
   add @gmail.com / verified-domain users).

   The flow is server-to-server **after** a one-time consent the
   operator does on their own laptop via ``scripts/ga_oauth_login.py``.
   No public callback URL or admin-UI button is involved — just a
   refresh-token JSON file the FastAPI server reads at runtime.

3. ``GAReportClient`` – a thin wrapper around ``google-analytics-data``
   that the admin "Analytics" page uses to query aggregates per share
   link. The client transparently picks whichever credentials path
   the operator configured (OAuth wins if both are set, since OAuth
   was explicitly set up on top of the service account). Importing
   the SDK is deferred so that local dev / tests don't need the
   dependency installed unless GA reporting is actually used.

GA4 does NOT expose individual visitor IPs (privacy/ToS); the most
fine-grained location data we can pull is country, region, city.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from app.config import get_settings

log = logging.getLogger("html_decks.analytics")

# Read-only is enough for what we display.
OAUTH_SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]


# ---------------------------------------------------------------------
# Client-side: gtag snippet injection
# ---------------------------------------------------------------------
GA_EVENT_NAME = "deck_view"


def render_ga_snippet(
    *,
    share_token: str,
    folder_uid: str,
    deck_slug: str,
    share_link_uid: str,
) -> str:
    """Return the ``<script>...</script>`` to splice into a deck page.

    Returns an empty string if GA injection is disabled (no
    GA_MEASUREMENT_ID configured), so the caller can blindly append.
    """
    s = get_settings()
    if not s.ga_enabled_for_injection:
        return ""

    measurement_id = s.ga_measurement_id.strip()

    # Two contexts need separate escaping:
    #  - the <script src="..."> attribute: HTML attribute escape
    #  - JS string literals inside the <script> body: json.dumps,
    #    which produces a fully-escaped double-quoted JS string.
    #
    # We also force-escape any literal "</" sequence in the JS string
    # to keep an attacker-controlled value from ever closing the
    # <script> element early. This is paranoia given json.dumps already
    # encodes "<" as "\u003c" when ensure_ascii=True (the default), but
    # we belt-and-suspenders it.
    def js_string(s: str) -> str:
        return json.dumps(s).replace("</", "<\\/")

    measurement_attr = escape(measurement_id, quote=True)
    measurement_js = js_string(measurement_id)

    params = {
        "share_token": share_token,
        "share_link_uid": share_link_uid,
        "folder_uid": folder_uid,
        "deck_slug": deck_slug,
    }
    params_js = json.dumps(params).replace("</", "<\\/")

    return (
        f'<script async src="https://www.googletagmanager.com/gtag/js?id={measurement_attr}"></script>\n'
        f"<script>\n"
        f"  window.dataLayer = window.dataLayer || [];\n"
        f"  function gtag(){{dataLayer.push(arguments);}}\n"
        f"  gtag('js', new Date());\n"
        f"  gtag('config', {measurement_js}, {{ 'send_page_view': true }});\n"
        f"  gtag('event', {js_string(GA_EVENT_NAME)}, {params_js});\n"
        f"</script>\n"
    )


def inject_ga_into_html(html: str, snippet: str) -> str:
    """Insert ``snippet`` into ``html``.

    Order of preference:
      1. Just before ``</head>`` (so gtag loads early)
      2. Otherwise just before ``</body>``
      3. Otherwise append to the end.
    """
    if not snippet:
        return html
    lower = html.lower()
    idx = lower.rfind("</head>")
    if idx == -1:
        idx = lower.rfind("</body>")
    if idx == -1:
        return html + snippet
    return html[:idx] + snippet + html[idx:]


# ---------------------------------------------------------------------
# OAuth 2.0 helpers (installed-app / Desktop-app flow)
# ---------------------------------------------------------------------
# Why the *installed* (Desktop) flow and not the web flow?
#
# The operator runs ``scripts/ga_oauth_login.py`` ONCE on their own
# laptop. That script opens their browser, completes Google's consent
# screen, captures the auth code on a transient localhost listener,
# exchanges it for an OAuth refresh token, and writes the token JSON
# to ``GA_OAUTH_TOKEN_FILE``. The operator then ships that file to
# the production server (or symlinks it from a secrets manager).
#
# From then on the FastAPI process talks to GA4 server-to-server using
# the cached refresh token — there is no public callback URL,
# no consent screen, and no admin-facing OAuth button to maintain.
#
# This is the path you take when GA4 won't accept a service-account
# email (typical for personal/non-domain GA properties).
class OAuthNotConfigured(RuntimeError):
    """Raised when an OAuth-related call happens without the env set."""


class OAuthTokenMissing(RuntimeError):
    """Raised when ``GA_OAUTH_TOKEN_FILE`` doesn't exist yet."""


def _installed_app_client_config() -> dict:
    """Build the dict that ``InstalledAppFlow.from_client_config`` expects.

    We use the dict form (vs. a client-secret JSON file) so the secrets
    stay in env vars and never need to live as a separate file.
    """
    s = get_settings()
    if not s.ga_oauth_configured:
        raise OAuthNotConfigured(
            "GA_OAUTH_CLIENT_ID and GA_OAUTH_CLIENT_SECRET must be set "
            "before running the OAuth login flow."
        )
    return {
        "installed": {
            "client_id": s.ga_oauth_client_id.strip(),
            "client_secret": s.ga_oauth_client_secret.strip(),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            # For "Desktop app" OAuth client IDs Google accepts any
            # http://localhost port; we let the SDK pick a free one.
            "redirect_uris": ["http://localhost"],
        }
    }


def run_installed_app_flow(*, port: int = 0):
    """Execute the one-time interactive OAuth flow on the operator's
    machine and return the resulting ``Credentials``.

    This pops up a browser tab via ``Flow.run_local_server``. It is
    only ever called from ``scripts/ga_oauth_login.py``.
    """
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as e:
        raise OAuthNotConfigured(
            "google-auth-oauthlib is not installed. Run "
            "`pip install -r requirements.txt` first."
        ) from e

    flow = InstalledAppFlow.from_client_config(
        _installed_app_client_config(), scopes=OAUTH_SCOPES
    )
    return flow.run_local_server(
        port=port,
        prompt="consent",            # force a fresh refresh_token
        access_type="offline",       # required for a refresh_token
        open_browser=True,
        authorization_prompt_message=(
            "\nVisit this URL to authorize html_decks to read your GA4 "
            "property:\n  {url}\n\n"
        ),
        success_message=(
            "Consent received. You may close this browser tab and return "
            "to the terminal."
        ),
    )


def save_oauth_credentials(creds) -> Path:
    """Persist a Credentials instance to the configured token file.

    The file includes the refresh token. We chmod 0600 so only the
    running user can read it.
    """
    s = get_settings()
    target = Path(s.ga_oauth_token_file).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = creds.to_json() if hasattr(creds, "to_json") else json.dumps(creds)
    target.write_text(payload, encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:  # pragma: no cover - filesystem-dependent
        pass
    return target


def load_oauth_credentials():
    """Load cached credentials from disk; raise if none exist.

    Returns a ``google.oauth2.credentials.Credentials`` (which the
    underlying client transport refreshes automatically as needed).
    """
    s = get_settings()
    path = Path(s.ga_oauth_token_file)
    if not path.is_file():
        raise OAuthTokenMissing(
            f"No cached OAuth token at {path}. Run "
            "`make ga-oauth-login` (or "
            "`python -m scripts.ga_oauth_login`) on your laptop, then "
            "copy the resulting file to the server."
        )
    try:
        from google.oauth2.credentials import Credentials
    except ImportError as e:  # pragma: no cover - SDK installed in prod
        raise GAUnavailable(
            "google-auth is not installed; cannot use OAuth credentials."
        ) from e

    data = json.loads(path.read_text(encoding="utf-8"))
    return Credentials.from_authorized_user_info(data, scopes=OAUTH_SCOPES)


def delete_oauth_credentials() -> bool:
    """Forget the cached refresh token. Returns True if a file was
    removed (False if there was nothing to remove). Currently only
    used by tests."""
    s = get_settings()
    path = Path(s.ga_oauth_token_file)
    if path.is_file():
        path.unlink()
        return True
    return False


# ---------------------------------------------------------------------
# Server-side: GA4 Data API wrapper
# ---------------------------------------------------------------------
# Pagination defaults. We deliberately keep the per-page count modest
# so a property with thousands of share links can't blow up the admin
# page. Recent-activity is hard-capped at 100 rows server-side
# (GA enforces our request `limit`), since the operator just wants
# "what happened lately" — not a full event log.
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
RECENT_OPENS_HARD_CAP = 100

# Earliest plausible GA4 date (the platform GA-launched in late 2020,
# so any date before that is effectively "all time" for any property).
_ALL_TIME_START_DATE = "2020-01-01"


def date_range_for_period(period: str | int | None) -> tuple[str, str]:
    """Map a UI period token to (start_date, end_date) for GA4.

    Accepts either an int (days back) or a string. The literal string
    ``"all"`` selects an effectively-unbounded range that GA4 will
    aggregate server-side — we never paginate / aggregate locally.
    """
    if period is None:
        period = "30"
    if isinstance(period, str) and period.strip().lower() == "all":
        return (_ALL_TIME_START_DATE, "today")
    try:
        days = int(period)
    except (TypeError, ValueError):
        days = 30
    # Clamp to keep individual queries cheap and the admin UI responsive.
    days = max(1, min(days, 365))
    return (f"{days}daysAgo", "today")


@dataclass(frozen=True)
class ReportRow:
    """A single row of a GA4 report, keyed by dimensions => metric."""
    dimensions: dict[str, str]
    metrics: dict[str, int]


@dataclass(frozen=True)
class LinkSummary:
    """Aggregate stats for a single share link."""
    share_link_uid: str
    total_opens: int
    unique_users: int


@dataclass(frozen=True)
class PaginatedSummaries:
    """One page of LinkSummary rows + the total count GA4 reported.

    ``total`` is GA4's ``row_count`` for the underlying query (i.e. the
    full result size, not what we paginated). Lets the UI render
    Prev/Next without a separate count query.
    """
    rows: list[LinkSummary]
    total: int
    page: int
    page_size: int

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page * self.page_size < self.total

    @property
    def num_pages(self) -> int:
        if self.total <= 0:
            return 1
        return (self.total + self.page_size - 1) // self.page_size


@dataclass(frozen=True)
class RecentOpen:
    """Per-minute aggregate (the closest GA4 lets us get to a 'recent
    activity log' without BigQuery export).

    NOTE: GA4 does NOT expose IP addresses. ``country`` / ``city`` are
    GA4's coarse geo dimensions.
    """
    when: str          # YYYYMMDDHHMM
    country: str
    city: str
    device: str
    opens: int


class GAUnavailable(RuntimeError):
    """Raised when GA reporting cannot be performed (SDK missing,
    credentials not configured, etc.)."""


class GAReportClient:
    """Wrapper around google-analytics-data BetaAnalyticsDataClient.

    Constructed lazily so importing this module is cheap even when GA
    isn't configured.
    """

    _DIMENSION_LINK = "customEvent:share_link_uid"
    _DIMENSION_TOKEN = "customEvent:share_token"

    def __init__(self) -> None:
        self._settings = get_settings()
        if not self._settings.ga_enabled_for_reporting:
            raise GAUnavailable(
                "GA reporting is not configured. Set GA_PROPERTY_ID and "
                "either GA_CREDENTIALS_FILE (service account) or "
                "GA_OAUTH_CLIENT_ID/SECRET + run `make ga-oauth-login` "
                "on your laptop to obtain a token "
                "(see ANALYTICS.md)."
            )
        try:
            from google.analytics.data_v1beta import BetaAnalyticsDataClient  # noqa: F401
        except ImportError as e:
            raise GAUnavailable(
                "google-analytics-data is not installed. "
                "Run `pip install google-analytics-data` (already in "
                "requirements.txt) and reinstall deps."
            ) from e
        self._mode, self._client = self._build_client()
        self._property = f"properties/{self._settings.ga_property_id.strip()}"

    @property
    def mode(self) -> str:
        """Either ``"oauth"`` or ``"service_account"`` – which
        credentials path was used to construct this client."""
        return self._mode

    def _build_client(self) -> tuple[str, Any]:
        """Pick credentials.

        Order of preference (deliberate):
          1. OAuth user-credentials (if a token file exists). The
             operator only sets up OAuth when the service-account
             email isn't accepted by the GA property, so when both
             paths are present OAuth is the one that actually works.
          2. Service-account credentials.
        """
        from google.analytics.data_v1beta import BetaAnalyticsDataClient

        if (
            self._settings.ga_oauth_configured
            and self._settings.ga_oauth_token_present()
        ):
            try:
                creds = load_oauth_credentials()
            except OAuthTokenMissing as e:
                raise GAUnavailable(str(e)) from e
            return "oauth", BetaAnalyticsDataClient(credentials=creds)

        if self._settings.ga_service_account_configured:
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(
                self._settings.ga_credentials_file.strip(),
                scopes=OAUTH_SCOPES,
            )
            return "service_account", BetaAnalyticsDataClient(credentials=creds)

        # Either OAuth is configured but not connected yet, or
        # nothing useful is configured.
        if self._settings.ga_oauth_configured:
            raise GAUnavailable(
                "OAuth client is configured but no refresh token file is "
                "present. Run `make ga-oauth-login` on your laptop, then "
                "copy the resulting GA_OAUTH_TOKEN_FILE to this server."
            )
        raise GAUnavailable(
            "No credentials are configured for GA4 reporting."
        )

    # -----------------------------------------------------------
    # Public methods (admin Analytics page)
    # -----------------------------------------------------------
    def per_link_summary(
        self,
        *,
        period: str | int = "30",
        link_uid: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> PaginatedSummaries:
        """Total opens + unique users grouped by share_link_uid.

        ``period`` is "{N}" for the last N days or "all" for an
        effectively-unbounded range. ``link_uid`` filters at GA so we
        never download more rows than we display. Pagination is
        applied at GA via ``offset``/``limit`` and the response's
        ``row_count`` is what we report as ``total``.
        """
        from google.analytics.data_v1beta.types import (
            DateRange,
            Dimension,
            Filter,
            FilterExpression,
            FilterExpressionList,
            Metric,
            OrderBy,
            RunReportRequest,
        )

        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE))
        offset = (page - 1) * page_size

        start_date, end_date = date_range_for_period(period)

        filters: list[FilterExpression] = [
            FilterExpression(
                filter=Filter(
                    field_name="eventName",
                    string_filter=Filter.StringFilter(value=GA_EVENT_NAME),
                )
            )
        ]
        if link_uid:
            filters.append(
                FilterExpression(
                    filter=Filter(
                        field_name=self._DIMENSION_LINK,
                        string_filter=Filter.StringFilter(value=link_uid),
                    )
                )
            )

        # Order by total opens DESC so the most-active links come first
        # — important when there are many links and we paginate.
        request = RunReportRequest(
            property=self._property,
            dimensions=[Dimension(name=self._DIMENSION_LINK)],
            metrics=[Metric(name="eventCount"), Metric(name="totalUsers")],
            date_ranges=[DateRange(start_date=start_date, end_date=end_date)],
            dimension_filter=FilterExpression(
                and_group=FilterExpressionList(expressions=filters)
            ),
            order_bys=[
                OrderBy(metric=OrderBy.MetricOrderBy(metric_name="eventCount"), desc=True)
            ],
            offset=offset,
            limit=page_size,
            return_property_quota=False,
        )
        resp = self._client.run_report(request)

        rows: list[LinkSummary] = []
        for r in resp.rows:
            uid = r.dimension_values[0].value or ""
            rows.append(
                LinkSummary(
                    share_link_uid=uid,
                    total_opens=int(r.metric_values[0].value or 0),
                    unique_users=int(r.metric_values[1].value or 0),
                )
            )
        return PaginatedSummaries(
            rows=rows,
            total=int(getattr(resp, "row_count", len(rows)) or 0),
            page=page,
            page_size=page_size,
        )

    def recent_opens(
        self,
        *,
        share_link_uid: str | None = None,
        period: str | int = "30",
        limit: int = RECENT_OPENS_HARD_CAP,
    ) -> list[RecentOpen]:
        """Minute-bucketed opens, optionally filtered to one share link.

        ``limit`` is hard-capped at ``RECENT_OPENS_HARD_CAP`` (100):
        this view is "what happened lately", not a full event log.
        For longer history use the GA4 web UI or a BigQuery export.
        """
        from google.analytics.data_v1beta.types import (
            DateRange,
            Dimension,
            Filter,
            FilterExpression,
            FilterExpressionList,
            Metric,
            OrderBy,
            RunReportRequest,
        )

        capped_limit = max(1, min(int(limit or RECENT_OPENS_HARD_CAP), RECENT_OPENS_HARD_CAP))
        start_date, end_date = date_range_for_period(period)

        filters: list[FilterExpression] = [
            FilterExpression(
                filter=Filter(
                    field_name="eventName",
                    string_filter=Filter.StringFilter(value=GA_EVENT_NAME),
                )
            )
        ]
        if share_link_uid:
            filters.append(
                FilterExpression(
                    filter=Filter(
                        field_name=self._DIMENSION_LINK,
                        string_filter=Filter.StringFilter(value=share_link_uid),
                    )
                )
            )

        request = RunReportRequest(
            property=self._property,
            dimensions=[
                Dimension(name="dateHourMinute"),
                Dimension(name="country"),
                Dimension(name="city"),
                Dimension(name="deviceCategory"),
            ],
            metrics=[Metric(name="eventCount")],
            date_ranges=[DateRange(start_date=start_date, end_date=end_date)],
            dimension_filter=FilterExpression(
                and_group=FilterExpressionList(expressions=filters)
            ),
            order_bys=[
                OrderBy(
                    dimension=OrderBy.DimensionOrderBy(dimension_name="dateHourMinute"),
                    desc=True,
                )
            ],
            limit=capped_limit,
        )
        resp = self._client.run_report(request)

        out: list[RecentOpen] = []
        for r in resp.rows:
            out.append(
                RecentOpen(
                    when=r.dimension_values[0].value or "",
                    country=r.dimension_values[1].value or "(unknown)",
                    city=r.dimension_values[2].value or "(unknown)",
                    device=r.dimension_values[3].value or "(unknown)",
                    opens=int(r.metric_values[0].value or 0),
                )
            )
        return out


def try_get_client() -> GAReportClient | None:
    """Helper for routes: return a client or None (and log) on failure."""
    try:
        return GAReportClient()
    except GAUnavailable as e:
        log.info("Analytics disabled: %s", e)
        return None
    except Exception as e:  # pragma: no cover - defensive
        log.exception("Failed to construct GA client: %s", e)
        return None
