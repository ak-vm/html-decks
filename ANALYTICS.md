# Analytics setup (Google Analytics 4)

`html_decks` ships with **optional** integration with Google Analytics
4 to track who opens which shared deck — without storing any of that
data in our local SQLite DB.

There are two **independent** capabilities, each toggled by env vars:

| Capability | Env vars | What it does |
|---|---|---|
| **Snippet injection** | `GA_MEASUREMENT_ID` | When the public deck route renders an HTML deck, we inject the GA4 `gtag.js` loader and a `deck_view` event with custom parameters identifying the share link. |
| **Reporting (admin UI)** | `GA_PROPERTY_ID`, `GA_CREDENTIALS_FILE` | The admin **Analytics** page calls the GA4 Data API server-side to show totals + recent activity per share link. |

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

### 3a. Find your numeric Property ID

1. **Admin** → **Property settings**.
2. Copy **Property ID** (a 9-digit number, e.g. `123456789`). This is
   not the `G-...` Measurement ID.

### 3b. Create a GCP service account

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

### 3c. Grant the service account read access to the property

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

---

## 4. Wire the env vars

In `.env` (production) or your local dev `.env`:

```dotenv
# Snippet injection (any GA4 property)
GA_MEASUREMENT_ID=G-XXXXXXXXXX

# Reporting API (optional, requires service account)
GA_PROPERTY_ID=123456789
GA_CREDENTIALS_FILE=/etc/html_decks/ga-credentials.json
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
2. Both pills should read **enabled**.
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
| `Reporting API: disabled` shown                              | `GA_PROPERTY_ID` and/or `GA_CREDENTIALS_FILE` empty in `.env`. |
| `403 PERMISSION_DENIED ... Analytics Data API`               | The service account email is not added under GA4 **Property access management** (step 3c). |
| `404 google.api_core.exceptions.NotFound: 404 Property ...`  | `GA_PROPERTY_ID` is wrong. It's the *numeric* ID under Admin → Property settings, not the `G-...` measurement ID. |
| `cannot find file: /etc/html_decks/ga-credentials.json`      | Path or permissions wrong; ensure the service user can read the file. |
| Aggregates table is empty even though events show in GA4 UI  | Custom dimensions (step 2) not registered yet, OR you registered them less than ~24h ago. |
| Browser CSP blocks `googletagmanager.com`                    | Already allowed in `app/main.py SecurityHeadersMiddleware`. If you reverse-proxy, ensure your proxy doesn't override the CSP header. |
