"""One-time interactive OAuth login for Google Analytics 4 reporting.

Run this on the **operator's own machine** (laptop / dev box) — not on
the production server — when the GA4 property won't accept a
service-account email. After completing the consent, this script
writes a refresh-token JSON file to ``GA_OAUTH_TOKEN_FILE`` (default
``data/ga_oauth_token.json``). The FastAPI server then uses that file
to authenticate to GA4 server-to-server with no further browser
interaction.

Usage::

    # 1. In Cloud Console, create an OAuth 2.0 Client ID of type
    #    "Desktop app". Copy the client_id + client_secret into your
    #    .env (GA_OAUTH_CLIENT_ID + GA_OAUTH_CLIENT_SECRET).
    # 2. On your laptop:
    make ga-oauth-login
    #    or:
    python -m scripts.ga_oauth_login
    # 3. A browser tab opens; sign in with the Google account that
    #    has access to the GA4 property; click "Allow".
    # 4. The token file is written. Copy it to the server, e.g.:
    scp data/ga_oauth_token.json prod:/etc/html_decks/

The token file refreshes itself in-place (the underlying SDK rewrites
the access token portion when refreshed) so you only ever do this
once per Google account / GA property pair, until you rotate the
OAuth client secret in the Cloud Console.
"""

from __future__ import annotations

import sys

from app.analytics import (
    OAuthNotConfigured,
    run_installed_app_flow,
    save_oauth_credentials,
)
from app.config import get_settings


def main() -> int:
    s = get_settings()

    if not s.ga_oauth_configured:
        print(
            "ERROR: GA_OAUTH_CLIENT_ID and GA_OAUTH_CLIENT_SECRET must be set "
            "in .env before running this script.",
            file=sys.stderr,
        )
        return 2

    print("Starting Google OAuth flow for GA4 reporting...")
    print(f"  Token will be written to: {s.ga_oauth_token_file}")
    print(f"  Scope:                    https://www.googleapis.com/auth/analytics.readonly")
    print()

    try:
        creds = run_installed_app_flow()
    except OAuthNotConfigured as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not getattr(creds, "refresh_token", None):
        print(
            "ERROR: Google did not return a refresh token. This usually "
            "means consent was already granted previously and Google "
            "skipped the prompt. Visit "
            "https://myaccount.google.com/permissions , revoke access "
            "for this OAuth client, and try again.",
            file=sys.stderr,
        )
        return 1

    target = save_oauth_credentials(creds)
    print()
    print(f"Success. Refresh token saved to: {target}")
    print(
        "Copy that file to your production server "
        f"(GA_OAUTH_TOKEN_FILE={s.ga_oauth_token_file}) "
        "and the FastAPI server will use it on the next request to "
        "/admin/analytics."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
