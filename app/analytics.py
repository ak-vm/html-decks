"""Google Analytics 4 helpers.

Two responsibilities:

1. ``render_ga_snippet(...)`` – produce the ``<script>`` block we inject
   into served deck pages so the viewer's browser sends pageview events
   to GA4 with our custom event parameters (``share_token``,
   ``share_link_uid``, ``folder_uid``, ``deck_slug``).

2. ``GAReportClient`` – a thin wrapper around ``google-analytics-data``
   that the admin "Analytics" page uses to query aggregates per share
   link. Importing the SDK is deferred so that local dev / tests don't
   need the dependency installed unless GA reporting is actually used.

Why custom **event parameters** (not custom dimensions directly)?
GA4's data model: events carry parameters; each parameter can be
**registered** in the property as a custom dimension to make it
queryable through the Data API. The injected JS therefore sends
``share_token`` etc. as event parameters, and ANALYTICS.md tells the
operator to register them in the GA4 admin UI as custom dimensions.

GA4 does NOT expose individual visitor IPs (privacy/ToS); the most
fine-grained location data we can pull is country, region, city.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from html import escape
from typing import Any

from app.config import get_settings

log = logging.getLogger("html_decks.analytics")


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
# Server-side: GA4 Data API wrapper
# ---------------------------------------------------------------------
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
                "GA_CREDENTIALS_FILE in .env (see ANALYTICS.md)."
            )
        try:
            from google.analytics.data_v1beta import BetaAnalyticsDataClient  # noqa: F401
        except ImportError as e:
            raise GAUnavailable(
                "google-analytics-data is not installed. "
                "Run `pip install google-analytics-data` (already in "
                "requirements.txt) and reinstall deps."
            ) from e
        self._client = self._build_client()
        self._property = f"properties/{self._settings.ga_property_id.strip()}"

    def _build_client(self):
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_file(
            self._settings.ga_credentials_file.strip(),
            scopes=["https://www.googleapis.com/auth/analytics.readonly"],
        )
        return BetaAnalyticsDataClient(credentials=creds)

    # -----------------------------------------------------------
    # Public methods (admin Analytics page)
    # -----------------------------------------------------------
    def per_link_summary(
        self,
        *,
        days: int = 30,
        link_uids: list[str] | None = None,
    ) -> list[LinkSummary]:
        """Total opens + unique users grouped by share_link_uid."""
        from google.analytics.data_v1beta.types import (
            DateRange,
            Dimension,
            Filter,
            FilterExpression,
            Metric,
            RunReportRequest,
        )

        request = RunReportRequest(
            property=self._property,
            dimensions=[Dimension(name=self._DIMENSION_LINK)],
            metrics=[Metric(name="eventCount"), Metric(name="totalUsers")],
            date_ranges=[DateRange(start_date=f"{days}daysAgo", end_date="today")],
            dimension_filter=FilterExpression(
                filter=Filter(
                    field_name="eventName",
                    string_filter=Filter.StringFilter(value=GA_EVENT_NAME),
                )
            ),
            limit=500,
        )
        resp = self._client.run_report(request)

        rows: list[LinkSummary] = []
        wanted = set(link_uids or [])
        for r in resp.rows:
            uid = r.dimension_values[0].value or ""
            if wanted and uid not in wanted:
                continue
            rows.append(
                LinkSummary(
                    share_link_uid=uid,
                    total_opens=int(r.metric_values[0].value or 0),
                    unique_users=int(r.metric_values[1].value or 0),
                )
            )
        return rows

    def recent_opens(
        self,
        *,
        share_link_uid: str | None = None,
        days: int = 30,
        limit: int = 100,
    ) -> list[RecentOpen]:
        """Minute-bucketed opens, optionally filtered to one share link.

        This is the closest the GA4 Data API gets to an event-level
        feed (true per-event detail requires a BigQuery export).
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
            date_ranges=[DateRange(start_date=f"{days}daysAgo", end_date="today")],
            dimension_filter=FilterExpression(
                and_group=FilterExpressionList(expressions=filters)
            ),
            order_bys=[
                OrderBy(
                    dimension=OrderBy.DimensionOrderBy(dimension_name="dateHourMinute"),
                    desc=True,
                )
            ],
            limit=limit,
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
