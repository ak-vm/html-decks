# html_decks

A small, self-hosted FastAPI app to organize and serve HTML decks
(single-file HTML presentations / pages) behind optional folder-level
passwords.

- **Admin** (you) signs in, creates folders, uploads HTML files, and
  toggles "share + password" per folder.
- **Viewers** open the share link. If the folder has a password they
  enter it once, and then they see the deck rendered as a normal HTML
  page.
- **Storage** is local: SQLite (WAL mode) for metadata, and the
  filesystem for the HTML files. No S3, no external services.

## Stack

- FastAPI + Uvicorn
- Jinja2 templates (admin UI only - viewers just see the deck)
- SQLAlchemy 2 + SQLite (WAL mode for safe concurrent reads)
- bcrypt + passlib for password hashing
- itsdangerous for signed, time-limited cookies (admin session +
  per-share unlock)
- slowapi for per-IP rate limiting on login & unlock endpoints

## Project layout

```
.
├── app/
│   ├── main.py           # FastAPI app factory + middleware
│   ├── config.py         # pydantic-settings (.env)
│   ├── database.py       # engine, WAL pragmas, get_db()
│   ├── models.py         # Admin / Folder / Deck
│   ├── security.py       # hashing, signed cookies, slugs, safe filenames
│   ├── dependencies.py   # FastAPI deps (current_admin)
│   ├── routers/
│   │   ├── auth.py       # /admin/login, /admin/logout
│   │   ├── admin.py      # /admin/* (CRUD folders + decks, share toggle)
│   │   └── public.py     # /s/{share_token}/* (viewer + password gate)
│   ├── templates/        # admin UI + public password / index pages
│   └── static/admin.css
├── scripts/
│   └── init_db.py        # creates SQLite tables (idempotent)
├── data/decks/           # uploaded HTML files (UUID filenames on disk)
├── db/html_decks.sqlite  # SQLite database (created on first run)
├── main.py               # uvicorn entry point: `uvicorn main:app`
├── environment.yml       # conda env definition (python only)
├── requirements.txt      # all Python dependencies
├── Makefile              # setup / run / clean targets
├── .env.example          # copy to .env and edit
├── DEPLOYMENT.md         # notes for the DevOps person
└── README.md
```

## First-time setup

You need `conda` (Miniconda or Anaconda) and `make` available.

```bash
# 1. Create conda env, install deps, init DB.
#    Also auto-copies .env.example -> .env if missing.
make setup

# 2. Edit .env: set a strong SECRET_KEY, ADMIN_USERNAME, ADMIN_PASSWORD,
#    COOKIE_SECURE=1 in prod (HTTPS), APP_BASE_URL, WEB_CONCURRENCY, etc.
#    The admin credentials live ONLY in .env – they are never written
#    to the database.
$EDITOR .env

# 3. Start the server
make run            # development (uvicorn --reload)
# or
make run-prod       # production (gunicorn + uvicorn workers, TZ=UTC)
# -> http://127.0.0.1:8000  (redirects to /admin/login)
```

`make setup` will:
1. Create the conda environment `html_decks` from `environment.yml`
2. `pip install -r requirements.txt` into it
3. Copy `.env.example` to `.env` if no `.env` exists yet
4. Run `scripts/init_db.py` to create `db/html_decks.sqlite` and tables

There is no separate "create admin" step. The admin user + password
are read from `.env` at every login. To rotate the admin password,
edit `ADMIN_PASSWORD` in `.env` and restart the app — every existing
admin session cookie is automatically invalidated (the cookie carries
a fingerprint of the configured password).

### Production runner

```bash
# Workers and threads come from .env (or override on the command line):
WEB_CONCURRENCY=4 UVICORN_THREADS=1 make run-prod
```

`make run-prod` starts gunicorn with the uvicorn worker class:

* `--workers $WEB_CONCURRENCY` — process count (default `2`, set
  to roughly the number of vCPUs on your VM).
* `--threads $UVICORN_THREADS` — threads per worker (default `1`;
  bump only if you really need it — SQLite serialises writers).
* `--bind 127.0.0.1:8000` — only listens on localhost; front it with
  nginx / ALB to serve `:443`.
* `TZ=UTC` is set for the entire process tree, and the FastAPI app
  also calls `time.tzset()` on import so every datetime / log
  timestamp is UTC.

Tip: regenerate `SECRET_KEY` with
`python -c "import secrets; print(secrets.token_urlsafe(64))"` and
paste it into `.env`.

## Usage

### Admin

1. Visit `/admin/login`, sign in.
2. Create a folder.
3. Upload an HTML file (a self-contained `.html` / `.htm`, max 25 MB
   by default - tunable via `MAX_UPLOAD_MB` in `.env`).
4. On the folder page, tick "Make this folder shareable" and
   optionally "Require a password to view". Save.
5. Copy the public link shown (e.g.
   `https://yourhost/s/abc123.../`) and share it.
6. You can rotate the link at any time (invalidates the old one),
   replace the HTML file in place, rename or delete decks.

### Viewer

- Opens the share link.
- If the folder has a password, they're prompted once. After that,
  a signed cookie keeps them unlocked for `FOLDER_UNLOCK_MINUTES`
  (default 4 hours).
- Folder index lists every deck. Clicking one renders the HTML
  exactly as uploaded.

## Security model

- **Admin credentials live only in `.env`** (`ADMIN_USERNAME` /
  `ADMIN_PASSWORD`). They are never written to the database. The app
  refuses to start in production if `SECRET_KEY` or `ADMIN_PASSWORD`
  is missing, weak, or still the example placeholder.
- **Folder share passwords** ARE persisted (in the `folders` table)
  and are bcrypt-hashed; plaintext is never stored.
- **Public URLs** use random `secrets.token_urlsafe` share-tokens, not
  database ids. Tokens can be rotated to revoke access.
- **Sessions** are stateless signed cookies (`itsdangerous`) with
  HttpOnly + SameSite=Lax. Set `COOKIE_SECURE=1` once the site is
  served over HTTPS - this also enables HSTS.
- **CSP / headers**: every response gets a CSP, `X-Frame-Options`,
  `X-Content-Type-Options`, `Referrer-Policy`, and
  `Permissions-Policy`. The CSP allows inline JS/CSS so user-uploaded
  decks render, but blocks cross-origin loads (no exfiltration).
- **Rate limiting**: login and folder-unlock endpoints are limited to
  10 attempts/minute per IP via `slowapi`.
- **Uploads**: extension and content-type whitelist (`html` / `htm`),
  size cap, and we never write user-supplied filenames to disk - we
  generate a UUID filename and only keep the user's name as metadata.
- **Path traversal**: deck files are looked up by db row, then we
  verify the resolved path stays under `data/decks/`.

## What about S3?

Not used. All HTML files live under `data/decks/` on the VM. To move
to S3 later you'd swap the file-read in `app/routers/public.py` and
the file-write in `app/routers/admin.py` for boto3 calls; the rest of
the app does not care.

## Running on AWS

See [DEPLOYMENT.md](./DEPLOYMENT.md) for ports, systemd, nginx, and
backup notes for the DevOps person.
