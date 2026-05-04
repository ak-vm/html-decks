# Deployment notes (for DevOps)

This is a single-box FastAPI app with a local SQLite database and a
local file directory. It's designed to run on any small Linux VM
(e.g. AWS EC2 `t3.small` / `t4g.small`). No managed services are
required.

## TL;DR

- **App listens on**: `127.0.0.1:8000` (uvicorn / gunicorn)
- **Public ingress**: nginx (or ALB) terminates TLS on `443` and
  proxies to `127.0.0.1:8000`
- **Open ports on the security group**:
  - `443/tcp` from `0.0.0.0/0` (HTTPS, public traffic)
  - `80/tcp`  from `0.0.0.0/0` (HTTP, only for Let's Encrypt redirect)
  - `22/tcp`  from your office / bastion CIDR (SSH)
  - **Do NOT** expose `8000/tcp` to the internet. The app should only
    be reachable through nginx/ALB.
- Outbound: only what your distro needs for `apt`/`yum` and for
  Let's Encrypt renewal (`80/443` outbound).

## 1. Provision the VM

A minimal Ubuntu 22.04 / 24.04 box is enough.

```bash
sudo apt update && sudo apt install -y \
    git make nginx ca-certificates \
    build-essential \
    wget bzip2

# Miniconda (the Makefile uses conda)
wget https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh
bash Miniconda3-latest-Linux-x86_64.sh -b -p /opt/miniconda
echo 'export PATH=/opt/miniconda/bin:$PATH' | sudo tee /etc/profile.d/conda.sh
. /etc/profile.d/conda.sh
```

Create a dedicated unprivileged user (recommended):

```bash
sudo useradd -m -s /bin/bash htmldecks
sudo -iu htmldecks
git clone <your-repo-url> ~/html-decks
cd ~/html-decks
make setup            # creates env + .env + DB
$EDITOR .env          # set SECRET_KEY, ADMIN_PASSWORD, COOKIE_SECURE=1, etc.
```

There is no `create_admin` step — the admin user lives only in
`.env`. Rotate the admin password by editing `ADMIN_PASSWORD` in
`.env` and restarting the service; all old admin sessions die.

## 2. `.env` for production

In `~/html-decks/.env` set at minimum:

```dotenv
APP_ENV=production
APP_HOST=127.0.0.1            # ONLY listen on localhost; nginx fronts us
APP_PORT=8000
APP_BASE_URL=https://decks.example.com

SECRET_KEY=<paste output of: python -c "import secrets; print(secrets.token_urlsafe(64))">
COOKIE_SECURE=1               # REQUIRED in APP_ENV=production (HTTPS only)

# Admin credentials live ONLY in .env (no DB row, no signup endpoint).
# To rotate: edit ADMIN_PASSWORD here and restart the service.
ADMIN_USERNAME=<your-admin>
ADMIN_PASSWORD=<a-strong-password-min-8-chars>

# Production runner (`make run-prod` and the systemd unit below)
WEB_CONCURRENCY=2             # number of gunicorn worker processes
UVICORN_THREADS=1             # threads per worker (keep low for SQLite)

MAX_UPLOAD_MB=25
DATABASE_URL=sqlite:///db/html_decks.sqlite
DECKS_DIR=data/decks
```

The app refuses to start in `APP_ENV=production` if `SECRET_KEY` is
weak, `ADMIN_PASSWORD` is the placeholder / shorter than 8 chars, or
`COOKIE_SECURE` is `0`.

## 3. systemd service (gunicorn + uvicorn workers)

Create `/etc/systemd/system/html-decks.service`:

```ini
[Unit]
Description=html_decks FastAPI server (gunicorn + uvicorn workers)
After=network.target

[Service]
Type=simple
User=htmldecks
Group=htmldecks
WorkingDirectory=/home/htmldecks/html-decks
# Force UTC for the entire process tree.
Environment="TZ=UTC"
Environment="PATH=/opt/miniconda/envs/html_decks/bin:/usr/bin:/bin"
# Worker count comes from .env (WEB_CONCURRENCY); falls back to 2.
EnvironmentFile=/home/htmldecks/html-decks/.env
ExecStart=/opt/miniconda/envs/html_decks/bin/gunicorn main:app \
    --workers ${WEB_CONCURRENCY} \
    --threads ${UVICORN_THREADS} \
    --worker-class uvicorn.workers.UvicornWorker \
    --bind 127.0.0.1:8000 \
    --timeout 60 \
    --graceful-timeout 30 \
    --keep-alive 5 \
    --access-logfile - \
    --error-logfile - \
    --forwarded-allow-ips 127.0.0.1
Restart=on-failure
RestartSec=3
# Hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=read-only
ReadWritePaths=/home/htmldecks/html-decks/db /home/htmldecks/html-decks/data

[Install]
WantedBy=multi-user.target
```

Then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now html-decks
sudo systemctl status html-decks
```

Notes:
- `WEB_CONCURRENCY=2` is fine for SQLite (WAL handles concurrent
  readers). Don't go above 4 unless you're benchmarking — SQLite
  serialises writers and you'll just see contention.
- `--forwarded-allow-ips=127.0.0.1` makes gunicorn/uvicorn trust
  `X-Forwarded-Proto`/`-For` from nginx so HTTPS is detected.
- `EnvironmentFile=...` lets systemd read the same `.env` your
  Makefile / dev runner reads. Make sure that file is mode `600` and
  owned by the `htmldecks` user (`chmod 600 .env && chown htmldecks .env`).
- `TZ=UTC` is set above; the FastAPI app also calls `time.tzset()` on
  import, so all log timestamps and `datetime.now()` results are UTC.

## 4. nginx + TLS

Install certbot and nginx, then create
`/etc/nginx/sites-available/html-decks`:

```nginx
server {
    listen 80;
    server_name decks.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name decks.example.com;

    ssl_certificate     /etc/letsencrypt/live/decks.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/decks.example.com/privkey.pem;

    # html decks can be sizeable; raise from default 1m if needed.
    client_max_body_size 30m;

    # Sensible defaults
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
        proxy_http_version 1.1;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/html-decks /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d decks.example.com
```

Make sure `client_max_body_size` is at least
`MAX_UPLOAD_MB + a few MB`.

## 5. Security group / firewall summary

| Port | Proto | Source           | Purpose                   |
|------|-------|------------------|---------------------------|
| 22   | TCP   | your office CIDR | SSH                       |
| 80   | TCP   | 0.0.0.0/0        | HTTP -> redirect + ACME   |
| 443  | TCP   | 0.0.0.0/0        | HTTPS public traffic      |
| 8000 | TCP   | (none)           | App - keep PRIVATE        |

If you put the box behind an AWS ALB instead of nginx:
- ALB target group health check: `GET /healthz`
- Listener `443` -> target group on `8000` (app must still bind to
  the private IP, not `0.0.0.0`, or restrict via the security group)
- Set `--forwarded-allow-ips` to the ALB subnet CIDRs

## 6. Backups

Two things to back up:

1. `db/html_decks.sqlite` (and the WAL/SHM siblings if present).
   Safe online backup:
   ```bash
   sqlite3 db/html_decks.sqlite ".backup '/var/backups/html_decks-$(date +%F).sqlite'"
   ```
2. `data/decks/` (the actual HTML files).

A nightly `cron`/`systemd-timer` to `aws s3 sync` both into a private
S3 bucket is usually enough. Even though the app itself doesn't use
S3, your backups can.

## 7. Updating the app

```bash
sudo -iu htmldecks
cd ~/html-decks
git pull
make install_deps      # if requirements.txt changed
make init_db           # safe; only ensures missing tables
sudo systemctl restart html-decks
```

## 8. Things to watch in logs

- Repeated `429 Too Many Requests` on `/admin/login` or
  `/s/.../unlock` -> someone is brute forcing. Consider tightening
  `slowapi` limits in code, or block the source IP at nginx/ALB.
- `413 Request Entity Too Large` -> raise `MAX_UPLOAD_MB` and nginx's
  `client_max_body_size`.
- Disk usage of `data/decks/` -> grows linearly with uploads. Alert
  when the partition is >80% full.
