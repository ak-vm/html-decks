# Analytics setup (Google Analytics 4)

`html_decks` ships with **optional** integration with Google Analytics
4 to track who opens which shared deck — without storing any of that
data in our local SQLite DB.

There are two **independent** capabilities, each toggled by env vars:

| Capability | Env vars | What it does |
|---|---|---|
| **Snippet injection** | `GA_MEASUREMENT_ID` | When the public deck route renders an HTML deck, we inject the GA4 `gtag.js` loader and a `deck_view` event with custom parameters identifying the share link. |
| **Reporting (admin UI) — option A: service account** | `GA_PROPERTY_ID`, `GA_CREDENTIALS_FILE` | The admin **Analytics** page calls the GA4 Data API server-side using a GCP service-account key. Best when the GA4 property allows you to add the service-account email under Property Access. |
| **Reporting (admin UI) — option B: OAuth Client ID (Desktop)** | `GA_PROPERTY_ID`, `GA_OAUTH_CLIENT_ID`, `GA_OAUTH_CLIENT_SECRET`, `GA_OAUTH_TOKEN_FILE` | Same admin page, but authenticates as **the operator's own Google identity** instead of a service account. Use this when the property won't accept the service-account email (typical for personal-account GA properties: Domain Restricted Sharing, etc.). One-time consent on your laptop produces a refresh-token file you ship to the server. |

You can enable injection-only (cheapest) and read your numbers
directly in the GA4 web UI; or enable both and stay in the
`html_decks` admin.

> **Privacy note.** Google Analytics 4 deliberately does **not** expose
> individual viewer IP addresses through the Data API or the UI
> (privacy + GDPR). The most fine-grained location data we can pull
> is **country / region / city** (and city is "approximate"). If you
> need true per-event IP-level data you must export GA4 events to
> BigQuery — that's beyond the scope of this app.

---

## 1. Create a dedicated GA4 property (don't reuse your website's)

You want **separate** tracking for `html_decks` vs your marketing site
so the two data sets don't mix in reports.

1. Open <https://analytics.google.com/> and sign in.
2. Click the gear icon **Admin** (bottom left).
3. **Account** column → pick (or create) an account, e.g. "MyCompany".
4. **Property** column → **Create property**.
   - Name: `html_decks`
   - Reporting time zone: **(GMT+00:00) Coordinated Universal Time**
     — match the server (`TZ=UTC`).
   - Currency: anything.
5. Choose **Web** as the platform on the next screen.
6. Create a **Web data stream**:
   - Website URL: the public hostname you'll serve decks from
     (e.g. `https://decks.mycompany.com`). Use a placeholder like
     `https://example.com` if you don't have one yet — GA4 doesn't
     reject events from any origin.
   - Stream name: `html_decks-prod` (or `-staging`).
7. After creating the stream you'll see a **Measurement ID**
   (`G-XXXXXXXXXX`). **Copy it.**

> The data stream's *Measurement Protocol API secret* is **not**
> needed — we use the client-side `gtag.js` route, not Measurement
> Protocol.

---

## 2. Register custom dimensions

Out of the box, GA4 will collect our custom event parameters
(`share_token`, `share_link_uid`, `folder_uid`, `deck_slug`) but it
will not let you **report on them** until you register them as custom
dimensions.

1. **Admin** → in your `html_decks` property → **Custom definitions**.
2. **Create custom dimensions** (one row per parameter):

   | Dimension name   | Scope | Event parameter   |
   |------------------|-------|-------------------|
   | share_token      | Event | `share_token`     |
   | share_link_uid   | Event | `share_link_uid`  |
   | folder_uid       | Event | `folder_uid`      |
   | deck_slug        | Event | `deck_slug`       |

3. Save each one.

> **Note:** GA4 starts collecting *new* events with those dimensions
> immediately, but reports may take up to 24h before they show data.
> The `deck_view` event we send is a [custom event][custom-events] —
> it is recorded right away, but joins the property's event registry
> only after one event has actually fired.

[custom-events]: https://support.google.com/analytics/answer/12229021

---

## 3. (Optional) Enable Reporting API access

Skip this section if you only want to read your numbers in the GA4 web
UI. Do this section if you want the in-app **Analytics** page to work.

You have **two interchangeable** authentication paths. The FastAPI
server uses whichever you've configured (OAuth wins if both are set,
since OAuth is what you fall back to when service-account access
isn't possible).

### 3a. Find your numeric Property ID (both paths)

1. **Admin** → **Property settings**.
2. Copy **Property ID** (a 9-digit number, e.g. `123456789`). This is
   not the `G-...` Measurement ID.

### Option A: Create a GCP service account

The Data API authenticates with Google Cloud service-account
credentials.

1. Open <https://console.cloud.google.com/>.
2. Create (or pick) a project — e.g. `html-decks-analytics`.
3. **APIs & Services** → **Library** → search **Google Analytics Data
   API** → **Enable**.
4. **APIs & Services** → **Credentials** → **Create credentials** →
   **Service account**.
   - Name: `html-decks-reader`
   - Role: leave blank (we grant per-property below, not project-wide).
5. Click into the new service account → **Keys** → **Add Key** →
   **JSON**. A JSON file downloads — that is your credentials file.
6. Place it on the server, e.g.
   `/etc/html_decks/ga-credentials.json`, with mode `600` and owned
   by the html_decks service user.

#### 3a-1. Grant the service account read access to the property

1. In GA4: **Admin** → **Property access management** (or
   **Account access management** if you prefer broader scope).
2. **Add user** → paste the service account's email
   (`html-decks-reader@<project>.iam.gserviceaccount.com`).
3. Role: **Viewer**. (Reader-only is enough for the Data API.)

Note: In order to be able to add the service account's email to the property access management, you MIGHT need to update the Organization Policy.
Update the Organization Policy:
You need to add the Customer ID to the allowed values for that constraint:
- Go to the Organization Policies page in Google Cloud Console.
- Filter for Domain Restricted Sharing (iam.allowedPolicyMemberDomains).
- Click Manage Policy.
- If it's inheriting from a parent, select Override parent's policy.
- Select Merge parent's policy.
- Click Add a rule and set Policy values to Custom.
- In the Custom values field, enter your Customer ID (e.g., C0123abcd). (You can find the Customer ID in the admin.google.com workspace settings)
- Click Set Policy. It may take up to 7–10 minutes for this change to propagate

If you are NOT a Google Workspace admin (or the GA4 property is on a
personal Gmail account), updating the Organization Policy isn't
practical — use **Option B** below instead.

### Option B: OAuth Client ID (Desktop app) — operator-as-self

This authenticates the FastAPI server as **your own Google identity**
once via a one-time consent on your laptop. After that, the server
keeps a refresh token and talks to GA4 server-to-server (no further
browser interaction, no consent screen for end-users).

1. Cloud Console (any project, even the same one used for Option A):
   **APIs & Services** → **Library** → enable
   **Google Analytics Data API**.
2. **APIs & Services** → **OAuth consent screen**
   - User type: **External**.
   - App name, support email, developer email — fill in.
   - **Scopes** → **Add or remove scopes** → tick
     `https://www.googleapis.com/auth/analytics.readonly`. Save.
   - Under **Test users**, add the email addresses of the operator(s)
     who will run `make ga-oauth-login`. (Test mode is fine for an
     internal tool — no need to publish the consent screen.)
3. **APIs & Services** → **Credentials** → **Create credentials** →
   **OAuth client ID**.
   - Application type: **Desktop app**.
   - Name: `html-decks-cli`.
   - Click **Create**. Copy the **Client ID** and **Client secret**.
4. *No GA4 property change required* — your own Google account is
   already trusted by the property by virtue of having been added to
   it. That is precisely why this path works when service-account
   email rejection blocks Option A.

Then, **on your laptop** (NOT the prod server):

```bash
# 1. Add the OAuth env vars to .env (this is your laptop's .env)
GA_PROPERTY_ID=123456789
GA_OAUTH_CLIENT_ID=<copied client ID>.apps.googleusercontent.com
GA_OAUTH_CLIENT_SECRET=<copied client secret>
GA_OAUTH_TOKEN_FILE=credentials/ga_oauth_token.json

# 2. Run the consent flow. A browser tab opens; sign in with the
#    Google account that has access to the GA4 property.
make ga-oauth-login
# (or:  python -m scripts.ga_oauth_login )
# NOTE: OPEN THE CONSENT SCREEN IN CHROME (Safari has HTTP/HTTPS ISSUES)

# 3. The token is saved at GA_OAUTH_TOKEN_FILE.
ls -l data/ga_oauth_token.json

# 4. Copy it to the production server, mode 0600, same path:
scp data/ga_oauth_token.json prod:/etc/html_decks/ga_oauth_token.json
ssh prod "chmod 600 /etc/html_decks/ga_oauth_token.json"

# 5. On the server, point GA_OAUTH_TOKEN_FILE at the copied file:
GA_OAUTH_TOKEN_FILE=/etc/html_decks/ga_oauth_token.json
```

The token JSON contains a long-lived refresh token. The
`google-auth` SDK on the server transparently swaps it for fresh
1-hour access tokens whenever needed. You only re-run
`make ga-oauth-login` if:

* you rotate the OAuth client secret in Cloud Console;
* you revoke access at <https://myaccount.google.com/permissions>;
* the refresh token is unused for 6+ months (Google's idle expiry).

---

## 4. Wire the env vars

In `.env` (production):

```dotenv
# Snippet injection (any GA4 property)
GA_MEASUREMENT_ID=G-XXXXXXXXXX

# Reporting API: numeric property ID (required for both options)
GA_PROPERTY_ID=123456789

# --- Pick exactly one of the two reporting credentials paths ---

# Option A: service account
GA_CREDENTIALS_FILE=/etc/html_decks/ga-credentials.json

# Option B: OAuth Client ID (Desktop app); the token file is the
# refresh-token JSON you produced with `make ga-oauth-login`.
GA_OAUTH_CLIENT_ID=
GA_OAUTH_CLIENT_SECRET=
GA_OAUTH_TOKEN_FILE=/etc/html_decks/ga_oauth_token.json
```

Restart the app (`make run` or `make run-prod`).

---

## 5. Verify it works

### Snippet injection

1. Create a share link for any folder, open it in a browser.
2. Open DevTools → **Network** → filter `gtag`. You should see
   `gtag/js?id=G-XXXXXXXXXX` and a `collect` POST to
   `google-analytics.com/g/collect`.
3. In GA4 **Reports → Realtime**, you should see the event within
   ~30s.
4. After ~24h, **Reports → Engagement → Events** → `deck_view` will
   appear, and you can build an exploration grouped by your custom
   dimensions.

### Reporting in admin

1. Hit `https://your-host/admin/analytics`.
2. The Reporting pill should read **enabled** with either
   "via service account" (Option A) or "via OAuth user credentials"
   (Option B). If you see the **pending** pill, the OAuth env vars
   are set but the token file is missing — finish the
   `make ga-oauth-login` step.
3. The "Aggregate per share link" table populates after at least one
   event has been received and processed by GA4 (allow a few minutes
   on first setup).

---

## 6. What you can (and cannot) see

| Metric                            | Source                 | Notes |
|-----------------------------------|------------------------|-------|
| Total opens per share link        | GA4 Data API: `eventCount` | Filtered to event `deck_view`. |
| Unique viewers per share link     | GA4 Data API: `totalUsers` | Approximated from GA's `client_id` cookie. |
| Country / region / city           | GA4 Data API: `country`, `region`, `city` | City is approximate (radius ~50km). |
| Device category, OS, browser      | GA4 Data API           | Available. |
| **Per-event IP**                  | **Not available**      | GA4 truncates / does not return IP. Use BigQuery export if mandatory. |
| Real-time activity (last 30 min)  | GA4 `runRealtimeReport`| Not currently shown in admin; available in GA4 web UI. |

If you need IP-level audit logs, the simplest add-on is to enable
[GA4 → BigQuery linking][bq-link] (free for under 1M events/day) and
query BigQuery from a separate report. The BigQuery export schema
includes the masked IP and full geo fields.

[bq-link]: https://support.google.com/analytics/answer/9823238

---

## 7. Troubleshooting

| Symptom                                                      | Cause / fix |
|--------------------------------------------------------------|-------------|
| `Snippet injection: disabled` even though `GA_MEASUREMENT_ID` is set | The app didn't reload the env file. Restart with `make run-prod`. |
| `Reporting API: disabled` shown                              | `GA_PROPERTY_ID` is empty, OR neither Option A (`GA_CREDENTIALS_FILE`) nor Option B (`GA_OAUTH_CLIENT_ID` + `GA_OAUTH_CLIENT_SECRET`) is set. |
| `Reporting API: pending` shown                               | Option B env vars are set but the refresh-token file is missing on the server. Run `make ga-oauth-login` on your laptop and copy the resulting `GA_OAUTH_TOKEN_FILE` to the server. |
| `403 PERMISSION_DENIED ... Analytics Data API`               | (Option A) The service account email is not added under GA4 **Property access management**. (Option B) Your own Google account is not a Viewer/Editor on the GA4 property. |
| `404 google.api_core.exceptions.NotFound: 404 Property ...`  | `GA_PROPERTY_ID` is wrong. It's the *numeric* ID under Admin → Property settings, not the `G-...` measurement ID. |
| `cannot find file: /etc/html_decks/ga-credentials.json`      | (Option A) Path or permissions wrong; ensure the service user can read the file. |
| `No cached OAuth token at ...`                               | (Option B) You haven't run `make ga-oauth-login` on a machine with a browser, or the token wasn't copied to the server. |
| Re-running `make ga-oauth-login` doesn't return a refresh token | Google has cached your previous consent. Visit <https://myaccount.google.com/permissions>, revoke `html-decks-cli`, and re-run. |
| Aggregates table is empty even though events show in GA4 UI  | Custom dimensions (step 2) not registered yet, OR you registered them less than ~24h ago. |
| Browser CSP blocks `googletagmanager.com`                    | Already allowed in `app/main.py SecurityHeadersMiddleware`. If you reverse-proxy, ensure your proxy doesn't override the CSP header. |
