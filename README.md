# Webcam Manager

Webcam Manager is a self-hosted Docker service that fetches still images from
HTTP(S) webcams on a schedule, keeps a local cache, uploads them to one or more
servers over FTPS, SFTP or SCP, and monitors camera and upload availability.
Everything is configured and monitored in a password-protected web GUI.

![Webcam Manager dashboard with camera previews, status and recent events](docs/screenshots/dashboard.png)

## Quick start

Requirements: Docker with Compose v2, `git`, `openssl`, `curl`.

```bash
git clone https://github.com/reschcloud/webcam-manager.git
cd webcam-manager
./scripts/install.sh
```

The same script installs and updates. Without an action flag it installs a fresh
checkout (no `.env`) and updates an existing installation (`.env` present):

```bash
./scripts/install.sh              # install, or update if already installed
./scripts/install.sh --update     # force an update to the latest release tag
./scripts/install.sh --rollback   # restore the previous version and its data
./scripts/install.sh --help       # all options
```

`install.sh` creates `.env` with a random secret key and admin password, generates a
self-signed certificate, pulls the published GHCR image for the selected release,
starts the container and waits for it to become healthy. An update stops the container,
archives `data/` and `.env`, checks out the requested tag, pulls the matching image and
verifies health. Use `--build` only if you want to build the selected release yourself
instead of pulling the published image.

Open `https://localhost:8443/`, accept the self-signed certificate warning and sign in
with `admin` and the password stored in `.env` (`WCM_ADMIN_PASSWORD`, mode `0600`).

### Run the script outside a checkout

If you keep `install.sh` outside a checkout, set `WCM_REPO_URL` (or pass
`--repo-url`); the script clones into `$HOME/webcam-manager` (override with
`WCM_INSTALL_DIR` or `--dir`):

```bash
WCM_REPO_URL=https://github.com/reschcloud/webcam-manager.git ./install.sh
```

### Manual start

```bash
cp .env.example .env
# set a 32+ character WCM_SECRET_KEY and a strong WCM_ADMIN_PASSWORD, plus WCM_TZ;
# startup refuses the template values unless WCM_ALLOW_INSECURE_DEFAULTS=true
mkdir -p data certs
./scripts/gen-certs.sh certs localhost
docker compose pull
docker compose up -d
```

For a local build instead of the published image:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

## Features

- Periodic, wall-clock aligned snapshots with basic, digest, bearer, query-token and
  custom-header authentication.
- Per-camera/per-destination paths, timestamped archives and an optional fixed
  "latest" file (e.g. `current.jpg`) written atomically.
- Persistent upload queue with batching (one connection per destination per run),
  retries, backoff, expiry and supersede semantics for `latest` files.
- Email and Telegram destinations that send the newest image of each camera as a
  message, hourly, on any other interval or on a cron schedule.
- Camera outage detection with generated or custom fallback images placed under the
  expected remote filename, plus email/Telegram notifications on state transitions.
- Upload destination monitoring, active hours, mute, recovery threshold and optional
  frozen-image detection.
- Dashboard with 24 h / 7 d / 30 d availability, upload success rate, volume, queue
  backlog and free disk space.
- Quiet light/dark dashboard design aligned with
  [`microvms-acap`](https://github.com/reschcloud/microvms-acap), with an
  Auto / Light / Dark switch in the top bar, clearly raised tiles in light mode and
  concise inline help instead of hover-only tooltips.
- Self-signed HTTPS by default; designed to sit behind a TLS reverse proxy.
- Unified install/update script with rollback and backup helpers.

Architecture decisions are documented in [`adr/`](adr/). The implementation plan is in
[`PLAN.md`](PLAN.md).

## Configuration

All runtime settings use the `WCM_` prefix and are read from `.env` or the process
environment.

| Variable | Default | Purpose |
|---|---|---|
| `WCM_SECRET_KEY` | insecure placeholder | Encrypts stored credentials and signs sessions. Changing it makes stored secrets unreadable. |
| `WCM_SECRET_KEY_PREVIOUS` | empty | Decrypt-only fallback during key rotation. |
| `WCM_ADMIN_USER` | `admin` | GUI user. |
| `WCM_ADMIN_PASSWORD` | `admin` (refused) | GUI password; must be strong unless a hash is set. |
| `WCM_ADMIN_PASSWORD_HASH` | empty | Preferred scrypt hash; generate with `python -m app.cli hash-password`. |
| `WCM_SESSION_VERSION` | `1` | Changing this invalidates all issued sessions. |
| `WCM_ALLOW_INSECURE_DEFAULTS` | `false` | Only for local development; startup refuses default/short secrets otherwise. |
| `WCM_PORT` | `8443` | Listen port inside the container and target of the published port. |
| `WCM_PUBLISH_HOST` / `WCM_PUBLISH_PORT` | `0.0.0.0` / `8443` | Host address and port published by Compose. |
| `WCM_TLS_MODE` | `self-signed` | `self-signed`, `custom` or `off`. |
| `WCM_SSL_CERTFILE` / `WCM_SSL_KEYFILE` | `/certs/server.crt|key` | Certificate paths. |
| `WCM_CERT_HOST` | `localhost` | Hostname for generated certificate SAN. |
| `WCM_TLS_SAN` | empty | Extra SAN entries, e.g. `DNS:cams.example.com,IP:192.168.1.10`. |
| `WCM_KNOWN_HOSTS` | empty | Optional `known_hosts` file for strict SSH host key checking. |
| `WCM_TZ` | `UTC` | Timezone for filenames, active hours and display. Timestamps in the DB stay UTC. |
| `WCM_ROOT_PATH` | empty | Sub-path when behind a reverse proxy, e.g. `/webcams`. |
| `WCM_COOKIE_SECURE` | `true` | Set to `false` only for local HTTP development. |
| `WCM_TRUSTED_PROXIES` | empty | Comma-separated proxy IPs/CIDRs whose `X-Forwarded-*` headers are trusted. |
| `WCM_MAX_FETCH_CONCURRENCY` | `8` | Global parallel camera fetches. |
| `WCM_MAX_IMAGE_CONCURRENCY` | `4` | Global parallel Pillow decodes/conversions. |
| `WCM_MAX_UPLOAD_CONCURRENCY` | `4` | Global parallel destination workers. |
| `WCM_CLAIM_TIMEOUT_SECONDS` | `1800` | Stale in-progress upload claims are returned to the queue after this time. |
| `WCM_MAX_DOWNLOAD_BYTES` | `26214400` | Hard limit per camera response. |
| `WCM_LOG_LEVEL` | `INFO` | Python log level. |
| `WCM_SCHEDULER_ENABLED` | `true` | Disable scheduled captures (manual tests still work). |
| `WCM_PUID` / `WCM_PGID` | `1000` | UID/GID the container drops to. |

`data/` holds the SQLite database, snapshots, fallback images and backups. `certs/`
holds the generated certificate. Both are bind-mounted into the container.

## Using the GUI

### Destinations

Cameras can be created and previewed before any destination exists; images are then
only stored in the local cache. Create destinations when you want uploads. Supported
protocols:

- **FTPS** – explicit (`AUTH TLS`, normally port 21) or implicit (TLS from connect,
  normally port 990), password authentication, passive/active mode, optional
  certificate verification. The data connection reuses the control TLS session, which
  many vsftpd/ProFTPD setups require.
- **SFTP** – password or private key (RSA/ECDSA/Ed25519, optional passphrase).
- **SCP** – password or private key. Directories and atomic renames use SSH exec
  commands (`mkdir -p`, `mv`), so SCP-only servers work; disable *atomic upload* if
  the server has no shell and refuses temp files.
- **Email** – sends each image as an attachment, one message per image.
- **Telegram** – sends each image as a photo (as a document above 10 MB).

The base directory is absolute. Each camera link renders a relative directory below it.
"Test connection" writes, renames and deletes a test file in the base directory.

Each destination chooses when it uploads:

- **Right after capture** – a few seconds after each capture.
- **On a fixed interval** – every N minutes.
- **On a schedule (cron)** – at the times of a five-field crontab expression
  (`minute hour day month weekday`) in `WCM_TZ`, e.g. `0 8,12,18 * * *` for 8:00, 12:00
  and 18:00, or `*/15 6-20 * * 1-5` for every 15 minutes from 6 to 20 h on weekdays.
  The destination page shows the next three times. Everything queued until then is
  uploaded in one run; "Retry failed" still uploads at once.

Email and Telegram destinations use the mail server and the bot configured for
notifications under **Settings**, even when notifications themselves are switched off.
Each destination only chooses its recipients (email addresses or chat IDs); left empty,
the notification recipients are used. They send only the **newest image of each
camera** per run: an image that is still unsent when a newer one arrives is skipped
(the queue holds at most one waiting image per camera), and nothing is caught up after an outage. With *On a fixed interval* (the default for a
new email/Telegram destination: every 60 minutes) that means one image per camera per
interval; *Right after capture* sends every image. For cameras with several parameter
sets, only the first enabled set is sent. Fallback images are not sent; outages are
reported by notifications. "Save and test" sends a test image.

SSH host keys are strict by default: if the server exists in the configured
`known_hosts` (`WCM_KNOWN_HOSTS`), that key is enforced. A host that is not present is
pinned on first successful use (TOFU); later mismatches are rejected. Reset the pin in
the destination page only after verifying a legitimate key change.

### Cameras

- **Protocol and IP/domain belong to the camera.** Up to **three parameter sets per
  camera** add only the path and parameters, e.g. a small preview and a large snapshot.
  Each set has its own interval in minutes, optional active hours, local filename
  template and optional archive/current filename overrides.
- **Test this set** fetches and shows the image from the current unsaved form values.
  **Capture now** starts one manual capture for every enabled set.
- Snapshot interval in minutes with quick picks (minimum 10 s), optional active hours,
  fixed offset and random spread in seconds. Each set has its own wall-clock schedule.
- The destination editor always shows the resolved archive and current-image paths for
  every enabled set, using the current (unsaved) form values.
- Optional active window in `WCM_TZ`; outside it no captures run and no alarms fire.
- Failure threshold before "offline", recovery successes before "recovered", optional
  frozen-image threshold based on identical SHA-256 hashes.
- Fallback modes:
  - `off`
  - `once` – on the offline transition, upload only the latest filename
  - `every_slot` – for every missed slot, upload the fallback under the archive and
    latest filenames the real image would have used
- The placeholder image is set once under **Settings → Placeholder image**: your own
  image, or (without one) a generated "No signal" image with camera name and time. A
  camera can use its own image instead (camera page → *Advanced*). Both places show a
  preview of the image that would be uploaded, and of a newly chosen file before
  saving.
- Template placeholders: `{camera}`, `{camera_slug}`, `{variant}`, `{variant_slug}`,
  `{destination}`, `{destination_slug}`, `{timestamp}` (local, supports format specs),
  `{utc}`, `{date}`, `{time}`, `{ext}`.

### Snapshot URL presets

Each parameter set has an optional **Start this set from a camera brand** section.
Choosing a vendor fills only the set's path and parameters. The camera protocol,
IP/domain and authentication type are never overwritten. Changing resolution or Axis
compression updates the path immediately. The resolved request URL is always shown,
and **Test this set** checks the current values without saving.

| Vendor | Example | Per-request resolution | Per-request compression |
|---|---|---|---|
| **Axis** | `http://CAMERA-IP/axis-cgi/jpg/image.cgi?resolution=1280x720&compression=25` | yes | yes (`0..100`, higher = smaller/lower quality) |
| **Hikvision** | `http://CAMERA-IP/ISAPI/Streaming/channels/101/picture?videoResolutionWidth=1280&videoResolutionHeight=720` | optional, often ignored | no; set on device |
| **Reolink** | `http://CAMERA-IP/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=abc12345` | no | no; follows main stream |
| **Dahua** | `http://CAMERA-IP/cgi-bin/snapshot.cgi?channel=1` | no | no; follows snapshot format |
| **Amcrest** | `http://CAMERA-IP/cgi-bin/snapshot.cgi?channel=1` | no | no; follows snapshot format |
| **Uniview** | `http://CAMERA-IP/LAPI/V1.0/Channels/1/Media/Video/Streams/0/Snapshot` | no | no; stream 0 = main |

Notes:

- **Axis** is the only vendor here with documented resolution *and* compression per
  snapshot. Use Digest over HTTP, Basic over HTTPS. High quality ≈ 10–25, preview ≈ 75+.
- **Hikvision** uses Digest. Channel IDs are `camera × 100 + 1` (`101`, `201`, …).
  The width/height parameters are documented but frequently ignored on NVR/DVR;
  ISAPI has no quality parameter.
- **Reolink** channels are 0-based; `rs` is a cache-buster. Basic auth works on most
  firmware; the documented alternative is `user`/`password` query parameters.
- **Dahua/Amcrest** use channel 1-based numbering; `subtype` is not a documented
  snapshot parameter.
- **Uniview** uses Digest; stream `0` is main, `1` is sub.
- All URLs are HTTP examples. Use HTTPS where the camera supports it, and avoid
  embedding credentials in the URL (use the Authentication fields).
- Sources: [Axis VAPIX video streaming](https://developer.axis.com/vapix/network-video/video-streaming/),
  [Hikvision ISAPI guide](https://github.com/loozhengyuan/hikvision-sdk/blob/master/resources/isapi.pdf),
  [Reolink HTTP API v8](https://github.com/rgl/reolink-e1-zoom-playground/blob/main/reolink-camera-http-api-user-guide.pdf),
  [Amcrest/Dahua CGI SDK](https://s3.amazonaws.com/amcrest-files/AMCREST_CGI_SDK_API.pdf).

Uploads run through a persistent queue. A destination worker opens one connection per
run and delivers a batch. For a fixed `latest` filename, only the newest queued
version is uploaded after an outage. Retries back off 30 s, 2 min, 10 min, 30 min, then
hourly; transfers expire after the configured maximum age. Local files are kept while a
transfer is pending and also when a transfer failed, so "re-queue failed transfers"
can retry it; retention eventually removes them. Work queued for a destination that
is then disabled expires after the destination's maximum age as well, so its files
are not kept forever. With "Give up after" set to `0`, unsent files are kept until they
are delivered.

### Notifications

Configure SMTP (STARTTLS, SSL/TLS or plain) and/or Telegram in **Settings**. Each
trigger can be toggled: camera offline/recovery/stale, destination
offline/recovery, permanently failed fallback uploads, uploads that are given up,
and a nearly full data disk. Failed deliveries are retried every 5 minutes for up to
24 hours. Notifications are sent only
on state transitions. Muted cameras still detect outages but do not notify. Use the
test buttons to verify delivery.

## TLS and reverse proxy

Self-signed HTTPS is the default. The container renews the self-signed certificate at
startup once it expires within 30 days. Certificates are read only at startup, also in
`custom` mode: after renewing a custom certificate, restart the container. Webcam
Manager warns on the dashboard and by notification 30 days before the served
certificate expires.

For production, terminate TLS at a reverse proxy and optionally bind the container to
localhost:

```dotenv
# .env
WCM_TLS_MODE=off
WCM_PUBLISH_HOST=127.0.0.1
WCM_COOKIE_SECURE=true
WCM_TRUSTED_PROXIES=172.16.0.0/12
```

Caddy:

```caddyfile
webcams.example.com {
    reverse_proxy 127.0.0.1:8443
}
```

nginx:

```nginx
server {
    listen 443 ssl;
    server_name webcams.example.com;

    location / {
        proxy_pass http://127.0.0.1:8443;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        # Overwrite instead of appending: the app trusts only X-Forwarded-For
        # values from configured WCM_TRUSTED_PROXIES.
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}
```

Behind a sub-path, set `WCM_ROOT_PATH=/webcams` and **strip** the prefix before
forwarding to the app (the trailing slash in `proxy_pass` does this):

```nginx
location /webcams/ {
    proxy_pass http://127.0.0.1:8443/;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
}
```

Caddy: `handle_path /webcams/* { reverse_proxy 127.0.0.1:8443 }`.

If you keep the app's own TLS, use `https://127.0.0.1:8443` with certificate
verification disabled in the proxy, or add the self-signed certificate to the proxy
trust store.

## Operations

Install, update and rollback all use `scripts/install.sh`:

```bash
./scripts/install.sh                 # install, or update if already installed
./scripts/install.sh --update        # latest release tag, stop, data archive, pull, health check
./scripts/install.sh --ref v0.1.6    # specific release tag
./scripts/install.sh --build         # build the selected release instead of pulling GHCR
./scripts/install.sh --rollback      # previous commit/image + pre-update data archive
./scripts/install.sh --allow-dirty   # update with local changes in the worktree
./scripts/backup.sh                  # online SQLite backup + .env copy
./scripts/backup.sh --with-snapshots
./scripts/smoke-test.sh
docker compose logs -f webcam-manager
```

`scripts/update.sh` is kept as a deprecated wrapper around
`scripts/install.sh --update`. All scripts accept `--help`:

| Script | Purpose |
|---|---|
| `scripts/install.sh` | Install, update and roll back |
| `scripts/backup.sh` | Consistent database and `.env` backup |
| `scripts/gen-certs.sh` | Generate the self-signed certificate |
| `scripts/smoke-test.sh` | Start the configured image and check health/login (`--build` for a local build) |
| `scripts/release.sh` | Set version, tag and push a release |

`install.sh --update` pulls the target release image before stopping the running
container. It then stops the container, archives the complete `data/` directory
(database, snapshots, fallback images) plus `.env`, and restarts it after the new image
is healthy. Rollback fetches the previous image first, then restores the database,
payloads and `.env`. Expect update downtime proportional to the size of `data/`; for
very large caches, clean old snapshots first.

The update prints `Installed: <version> -> target: <version>`. It stops with an error
when the release tags cannot be fetched (instead of silently reinstalling the current
version); fix the repository access or pass `--offline` to use the tags already in the
checkout. When the target is already installed it does nothing (`--force` reinstalls),
and it refuses to downgrade unless a version is chosen with `--ref`.

Recovery points are written to `recovery/update-<timestamp>/` next to `.env` (mode
`0700`), outside the container-writable `data/` volume, so a compromised container
cannot plant a "backup" that a later rollback would execute on the host. Older
recovery points under `data/backups/` are still accepted, but strictly validated and
without restoring their `.env` copy. After a successful update only the newest three
recovery points are kept (`WCM_KEEP_RECOVERY_POINTS`); older and rolled-back ones are
removed, together with release images that neither the running installation nor a
remaining recovery point uses. Older recovery points under `data/backups/` are left
alone; remove them by hand.

### Container images and local builds

The default `docker-compose.yml` pulls `ghcr.io/reschcloud/webcam-manager:<version>`.
`install.sh` pins `WCM_IMAGE` in `.env` to the installed release tag and records
`WCM_BUILD=0`. `--build` switches to `webcam-manager:local` and uses
`docker-compose.build.yml`; this is useful for development (`--ref main --build`), forks,
or refs that have no published image. The base Compose file never builds implicitly.

Schema migrations run automatically at container start. Before a pending migration the
app writes a consistent SQLite backup to `data/backups/pre-migration-*.sqlite3`.

## Security notes

- Stored camera/destination credentials and notification tokens are encrypted with
  Fernet using an HKDF-derived key. The SQLite file alone is not enough to recover
  them; back up `.env` with the database.
- Startup **refuses** default or short secrets and the default admin password. Use
  `install.sh`, or set a 32+ character `WCM_SECRET_KEY` and a strong admin password.
  `WCM_ALLOW_INSECURE_DEFAULTS=true` exists only for local development.
- Single admin account. Prefer `WCM_ADMIN_PASSWORD_HASH` over a plaintext password.
  Sessions are tagged with `WCM_SESSION_VERSION`; changing it invalidates all sessions.
  Login attempts are rate limited (5/minute per client IP; proxy forwarding headers are
  trusted only from `WCM_TRUSTED_PROXIES`, using the rightmost untrusted address).
- CSRF tokens on every POST, strict CSP, `HttpOnly`/`SameSite` session cookie.
- HTTP library logs are kept at WARNING and a logging filter redacts query values and
  Telegram bot tokens. SMTP TLS verifies the server certificate; plaintext SMTP may not
  be used with authentication.
- Camera redirects are followed only within the same origin and never downgraded from
  HTTPS to HTTP, so credentials are not forwarded to another host.
- SSH host keys are strict by default; TOFU is an explicit opt-out per destination.
- `.env`, backups and generated keys are created with mode `0600`; the installer no
  longer prints the admin password to the terminal.
- The container runs as `WCM_PUID:WCM_PGID` (default 1000) after fixing volume
  ownership. No recursive `chown` is performed on every start.
- Reverse proxy access to camera/destination test endpoints is admin-only but can
  reach internal networks; this is inherent to the feature.

### Network egress

The container can reach any host configured as a camera or upload destination, plus
SMTP/Telegram (for notifications and email/Telegram destinations). In sensitive networks, restrict egress at the container/firewall level
to the required camera, NAS/SSH and notification endpoints, and keep management or
cloud metadata ranges out of reach. This limits the impact of a compromised admin
session.

For servers that cannot overwrite an existing file on rename, disable *atomic upload*;
the app intentionally never deletes the last good remote file on a rename failure.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# local HTTP instance (no scheduler, data under ./data)
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret WCM_COOKIE_SECURE=false \
WCM_TLS_MODE=off WCM_SCHEDULER_ENABLED=false WCM_ALLOW_INSECURE_DEFAULTS=true \
.venv/bin/uvicorn app.main:app --reload --port 8000

.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pyright
.venv/bin/pytest
```

Migrations:

```bash
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic upgrade head
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic check
```

Optional protocol tests against real servers:

```bash
docker compose -f docker-compose.test.yml up -d
WCM_TEST_SFTP_PORT=2222 WCM_TEST_SCP_PORT=2223 .venv/bin/pytest -m protocol
docker compose -f docker-compose.test.yml down
```

Key rotation:

```bash
# run inside the container or with the same WCM_* environment; the new key
# (at least 32 characters) is read from a prompt, or from stdin with --stdin
python -m app.cli rotate-key
# non-interactive: printf '%s\n' "$NEW_KEY" | python -m app.cli rotate-key --stdin
# then set WCM_SECRET_KEY to the new value and remove WCM_SECRET_KEY_PREVIOUS
```

## Troubleshooting

- **Login redirects back to the login page** – `WCM_COOKIE_SECURE=true` over plain
  HTTP. Use HTTPS or set it to `false` for local development.
- **FTPS connects but transfers fail** – enable passive mode; TLS session reuse is
  already implemented. For implicit FTPS choose the implicit mode and port 990.
- **SSH host key mismatch** – only after verifying the server, reset the pinned
  fingerprint in the destination page.
- **SCP upload fails on a restricted server** – disable *atomic upload*; the server
  must still allow directory creation via shell.
- **Camera returns 200 but no usable image** – HTML/login pages are rejected by image
  validation; check the camera authentication mode.
- **Container unhealthy** – `docker compose logs webcam-manager`. Ports, certificate
  paths and volume permissions are the usual causes.

## Releases

Tags of the form `vX.Y.Z` trigger `.github/workflows/release.yml`, which creates a
GitHub release from `docs/release-notes/<version>.md` and publishes a multi-arch
image to GHCR (`ghcr.io/reschcloud/webcam-manager`).

```bash
./scripts/release.sh <major.minor.patch>
```

The script requires a clean worktree and an existing release notes file, updates the
version in `app/__init__.py` and `pyproject.toml`, commits if needed, creates an
annotated tag and pushes it. Release notes are written in English; notes for older
releases remain in German.

## License

European Union Public Licence v1.2 only (`EUPL-1.2`), see [`LICENSE`](LICENSE).
EUPL-1.2 is a copyleft licence: if you distribute or communicate the work or a
modified version, the source must remain available under the EUPL or a compatible
licence listed in its appendix. The source is published at
<https://github.com/reschcloud/webcam-manager>, and the running web interface links
to it in the footer.

The dependency licence audit is documented in [`docs/licensing.md`](docs/licensing.md).
