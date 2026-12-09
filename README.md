# Webcam Manager

Webcam Manager is a Docker service that you operate on your own server. It gets still
images from HTTP(S) webcams on a schedule and keeps a local copy of each image. It
sends the images to destinations: FTPS, SFTP or SCP servers, email or Telegram. It
also monitors the cameras and the destinations. You set up and monitor all functions
in a web GUI. A password protects the GUI.

![Webcam Manager dashboard with camera previews, status and recent events](docs/screenshots/dashboard.png)

## Quick start

You need Docker with Compose v2, `git`, `openssl` and `curl`.

```bash
git clone https://github.com/reschcloud/webcam-manager.git
cd webcam-manager
./scripts/install.sh
```

The same script installs and updates. If you do not give an action flag, the script
does one of these steps:

- If there is no `.env` file, it installs a new checkout.
- If there is an `.env` file, it updates the installation.

```bash
./scripts/install.sh              # install, or update if already installed
./scripts/install.sh --update     # force an update to the latest release tag
./scripts/install.sh --rollback   # restore the previous version and its data
./scripts/install.sh --help       # all options
```

`install.sh` does these steps:

1. It makes `.env` with a random secret key and a random admin password.
2. It makes a self-signed certificate.
3. It pulls the published GHCR image for the selected release.
4. It starts the container and waits until the container is healthy.

An update stops the container and makes an archive of `data/` and `.env`. Then it
checks out the tag, pulls the image for that tag and checks the health of the
container. Use `--build` only if you want to build the release yourself.

Open `https://localhost:8443/`. Accept the warning about the self-signed certificate.
The dashboard is visible without sign-in. To change the configuration, select **Sign in**
and type the password in `.env` (`WCM_ADMIN_PASSWORD`, mode `0600`). There is no user name.

### Run the script outside a checkout

You can keep `install.sh` outside a checkout. Then set `WCM_REPO_URL` or use
`--repo-url`. The script clones the repository into `$HOME/webcam-manager`. To use a
different folder, set `WCM_INSTALL_DIR` or use `--dir`.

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

To build the image locally instead of the published image:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

## Functions

- Captures on a schedule that follows the clock. Authentication: basic, digest, bearer
  token, token in a query parameter or token in a header.
- Folders and file names for each camera and each destination. Archive files with the
  date and time in the name. An optional "latest" file (for example `current.jpg`).
  The server replaces the latest file in one step.
- A queue that keeps its data after a restart. One connection for each destination
  and each run. Retries with increasing delays, a maximum age, and only the newest
  version of a latest file.
- Email and Telegram destinations. They send camera images as messages: after each
  capture, at a fixed interval or on a cron schedule.
- The server keeps the newest image of each parameter set. Email and Telegram
  destinations send this image, or the first image after the send time. You select
  the set for each camera and destination.
- Detection of camera outages. During an outage, the destinations can get a
  placeholder image with the usual file name. Notifications by email or Telegram when
  the state changes.
- Monitoring of destinations, active hours, mute, a recovery threshold and an optional
  check for images that do not change.
- A dashboard with the availability for 24 h, 7 d and 30 d, the queue and the free
  disk space. The expand icon on a camera image opens a large view; arrow keys,
  buttons or a swipe go to the other cameras.
- A note in the footer when a newer release is on GitHub (`WCM_UPDATE_CHECK`).
- A calm light and dark design, aligned with
  [`microvms-acap`](https://github.com/reschcloud/microvms-acap). The top bar has an
  Auto / Light / Dark switch. Help text is on the page, not only in tooltips.
- Self-signed HTTPS as default. Use a TLS reverse proxy in front of the service.
- One script for install and update, with rollback and backup.

The architecture decisions are in [`adr/`](adr/). The implementation plan is in
[`PLAN.md`](PLAN.md).

## Configuration

All runtime settings start with `WCM_`. The service reads them from `.env` or from the
process environment.

| Variable | Default | Purpose |
|---|---|---|
| `WCM_SECRET_KEY` | insecure placeholder | Encrypts saved credentials and signs sessions. If you change it, the service cannot read the saved secrets. |
| `WCM_SECRET_KEY_PREVIOUS` | empty | Old key for decryption only, during a key rotation. |
| `WCM_ADMIN_PASSWORD` | `admin` (refused) | GUI password (sign-in needs no user name). It must be strong if no hash is set. |
| `WCM_ADMIN_PASSWORD_HASH` | empty | Recommended scrypt hash. Make it with `python -m app.cli hash-password`. |
| `WCM_SESSION_VERSION` | `1` | If you change it, all sessions stop. |
| `WCM_UPDATE_CHECK` | `true` | Asks the GitHub releases API every 12 h for a newer release. The footer shows it after sign-in. Set `false` to switch it off. |
| `WCM_ALLOW_INSECURE_DEFAULTS` | `false` | Only for local development. Without it, the service does not start with default or short secrets. |
| `WCM_PORT` | `8443` | Listen port in the container and target of the published port. |
| `WCM_PUBLISH_HOST` / `WCM_PUBLISH_PORT` | `0.0.0.0` / `8443` | Host address and port that Compose publishes. |
| `WCM_TLS_MODE` | `self-signed` | `self-signed`, `custom` or `off`. |
| `WCM_SSL_CERTFILE` / `WCM_SSL_KEYFILE` | `/certs/server.crt|key` | Certificate paths. |
| `WCM_CERT_HOST` | `localhost` | Host name in the SAN of the generated certificate. |
| `WCM_TLS_SAN` | empty | More SAN entries. Example: `DNS:cams.example.com,IP:192.168.1.10`. |
| `WCM_KNOWN_HOSTS` | empty | Optional `known_hosts` file for strict SSH host key checks. |
| `WCM_TZ` | `UTC` | Time zone for file names, active hours and the GUI. The database keeps UTC. |
| `WCM_ROOT_PATH` | empty | Sub-path behind a reverse proxy. Example: `/webcams`. |
| `WCM_COOKIE_SECURE` | `true` | Set it to `false` only for local HTTP development. |
| `WCM_TRUSTED_PROXIES` | empty | Proxy IPs or CIDRs, with commas between them. The service trusts their `X-Forwarded-*` headers. |
| `WCM_MAX_FETCH_CONCURRENCY` | `8` | Maximum number of camera requests at the same time. |
| `WCM_MAX_IMAGE_CONCURRENCY` | `4` | Maximum number of image conversions at the same time. |
| `WCM_MAX_UPLOAD_CONCURRENCY` | `4` | Maximum number of destinations that send at the same time. |
| `WCM_CLAIM_TIMEOUT_SECONDS` | `1800` | After this time, an image that is "in progress" goes back into the queue. |
| `WCM_MAX_DOWNLOAD_BYTES` | `26214400` | Maximum size of one camera response. |
| `WCM_LOG_LEVEL` | `INFO` | Python log level. |
| `WCM_SCHEDULER_ENABLED` | `true` | Set it to `false` to stop scheduled captures. Manual tests continue to work. |
| `WCM_PUID` / `WCM_PGID` | `1000` | UID and GID of the container process. |

`data/` contains the SQLite database, the images, the placeholder images and the
backups. `certs/` contains the generated certificate. The container mounts the two
folders.

## Use the GUI

### Destinations

You can add a camera and see its image before you add a destination. Without a
destination, the images stay in the local cache. Add a destination to send the images.
These types are available:

- **FTPS**: explicit TLS (`AUTH TLS`, usually port 21) or implicit TLS (TLS from the
  start, usually port 990). Password authentication, passive or active mode and an
  optional certificate check. The data connection uses the TLS session of the control
  connection again. Many vsftpd and ProFTPD servers need this.
- **SFTP**: password or private key (RSA, ECDSA or Ed25519, optional passphrase).
- **SCP**: password or private key. Folders and renames use SSH commands (`mkdir -p`,
  `mv`). Thus, servers with only SCP also work. If the server has no shell and refuses
  temporary files, turn off *Send to a temporary file first*.
- **Email**: sends each image as an attachment. Each message contains one image.
- **Telegram**: sends each image as a photo. An image larger than 10 MB goes as a
  document.

The remote folder is an absolute path. Each camera adds a relative folder below it.
"Test connection" writes a test file to the remote folder, renames it and deletes it.

Each destination has a send time:

- **Right after capture**: some seconds after each capture.
- **On a fixed interval**: each N minutes.
- **On a schedule (cron)**: at the times of a crontab expression with five fields
  (`minute hour day month weekday`) in `WCM_TZ`. Example: `0 8,12,18 * * *` sends at
  8:00, 12:00 and 18:00. `*/15 6-20 * * 1-5` sends each 15 minutes from 6:00 to 20:59,
  Monday to Friday. The destination page shows the next three times. One run sends
  all images in the queue. "Send failed images again" sends at once.

Each destination type has an icon in the GUI. The GUI uses only icons from Material
Design Icons (MDI).

Email and Telegram destinations use the mail server and the bot from **Settings**.
This is also true when the notifications are off. Each destination has only its
recipients: email addresses or chat IDs. If the field is empty, the destination uses
the recipients of the notifications.

The server keeps the newest image of each parameter set of each camera. On an
interval or a schedule, an email or Telegram destination sends one image of each
camera at each send time. Select the image on the destination page:

- **Newest image at the send time**: the image that the server has at the send time.
- **First image after the send time**: the first image that the camera captures after
  the send time. The destination sends it immediately.

The destination does not send the same image two times. Images are not in the queue
before the send time. Thus, the queue and the list "Last images sent" contain only the
images that the destination sends. With **Right after capture**, the destination sends
each image. A new email or Telegram destination uses an interval of 60 minutes.

If the camera has no new image since the last send time, the destination sends
nothing. For a camera with more than one parameter set, select the set for each email
or Telegram destination on the camera page (**Parameter Set**). The default is the first
active set. These destinations do not send placeholder images. The notifications tell
you about outages. "Save and test" sends a test image.

SSH host keys are strict by default. If the server is in the `known_hosts` file
(`WCM_KNOWN_HOSTS`), the service uses that key. For a server that is not in the file,
the service keeps the key from the first good connection (TOFU). After that, it refuses
a different key. Reset the kept key on the destination page only if you know that the
key of the server changed.

### Cameras

- **The protocol and the IP address or domain belong to the camera.** A camera has up
  to **three parameter sets**. Each set adds only its path and its parameters. Example:
  a small preview and a large image.
- Each set has its interval in minutes, optional active hours and optional file names
  for the archive and the latest file.
- **Test** gets one image with the values on the page and shows it. It does not save
  the values. **Capture now** starts one capture for each active set.
- The interval is in minutes. The minimum is 10 seconds. There are buttons for usual
  intervals. Next to the interval, each set can have a random delay in seconds. Each
  set has its own schedule that follows the clock.
- For each destination, the camera page shows the archive path and the latest path of
  each active set. It uses the values on the page, also when you did not save them.
- Active hours use `WCM_TZ`. Outside the active hours, there are no captures and no
  alarms.
- A failure threshold sets when a camera is "offline". A recovery threshold sets when
  it is "online" again. An optional threshold finds images that do not change (same
  SHA-256 hash).
- The server saves the local copies with a fixed file name. You cannot change it.
- When offline:
  - `off`: send nothing.
  - `once`: when the camera goes offline, send the placeholder one time, only as the
    latest file.
  - `every_slot`: for each capture that fails, send the placeholder with the archive
    name and the latest name of the missing image.
- Set the placeholder image in **Settings → Placeholder image**. Use your image or the
  generated "No signal" image with the camera name and the time. A camera can also have
  its own image (camera page → *Advanced*). The two pages show the image that the
  destinations get. They also show a new file before you save it.
- Placeholders in file names: `{camera}`, `{camera_slug}`, `{variant}`,
  `{variant_slug}`, `{destination}`, `{destination_slug}`, `{timestamp}` (local time,
  with format specs), `{utc}`, `{date}`, `{time}`, `{ext}`.

### Camera paths by brand

Each parameter set has the section **Find the path from the camera brand**. When you
select a brand, the GUI fills in only the path and the parameters of the set. It does
not change the protocol, the IP address or domain, or the authentication. When you
change the resolution or the Axis compression, the path changes immediately. The GUI
always shows the full URL. **Test** checks the values without saving them.

| Brand | Example | Resolution per request | Compression per request |
|---|---|---|---|
| **Axis** | `http://CAMERA-IP/axis-cgi/jpg/image.cgi?resolution=1280x720&compression=25` | yes | yes (`0..100`, higher = smaller file, lower quality) |
| **Hikvision** | `http://CAMERA-IP/ISAPI/Streaming/channels/101/picture?videoResolutionWidth=1280&videoResolutionHeight=720` | optional, often ignored | no, set it on the device |
| **Reolink** | `http://CAMERA-IP/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=abc12345` | no | no, same as the main stream |
| **Dahua** | `http://CAMERA-IP/cgi-bin/snapshot.cgi?channel=1` | no | no, same as the snapshot format |
| **Amcrest** | `http://CAMERA-IP/cgi-bin/snapshot.cgi?channel=1` | no | no, same as the snapshot format |
| **Uniview** | `http://CAMERA-IP/LAPI/V1.0/Channels/1/Media/Video/Streams/0/Snapshot` | no | no, stream 0 = main |

Notes:

- **Axis** is the only brand in this list with documented resolution *and* compression
  for each image. Use Digest over HTTP and Basic over HTTPS. High quality: 10 to 25.
  Preview: 75 or more.
- **Hikvision** uses Digest. The channel ID is `camera × 100 + 1` (`101`, `201`, …).
  The documentation has width and height parameters, but many NVR and DVR devices
  ignore them. ISAPI has no quality parameter.
- **Reolink** channels start at 0. `rs` prevents a cached response. Basic
  authentication works on most firmware. The documented alternative is the query
  parameters `user` and `password`.
- **Dahua and Amcrest** channels start at 1. `subtype` is not a documented snapshot
  parameter.
- **Uniview** uses Digest. Stream `0` is the main stream, `1` is the sub stream.
- All URLs are HTTP examples. Use HTTPS if the camera supports it. Do not put
  credentials in the URL. Use the authentication fields.
- Sources: [Axis VAPIX video streaming](https://developer.axis.com/vapix/network-video/video-streaming/),
  [Hikvision ISAPI guide](https://github.com/loozhengyuan/hikvision-sdk/blob/master/resources/isapi.pdf),
  [Reolink HTTP API v8](https://github.com/rgl/reolink-e1-zoom-playground/blob/main/reolink-camera-http-api-user-guide.pdf),
  [Amcrest/Dahua CGI SDK](https://s3.amazonaws.com/amcrest-files/AMCREST_CGI_SDK_API.pdf).

### Queue

The destinations get their images through a queue. The queue keeps its data after a
restart. For each run, a destination opens one connection and sends a batch. After an
outage, a fixed latest file gets only the newest image. The delays between attempts
are 30 s, 2 min, 10 min, 30 min, then 1 h. An image expires after the maximum age of
the destination.

The server keeps the local file while the image is in the queue. It also keeps the
file when the image failed, so that "Send failed images again" can send it. The
retention removes the file later. Images for a destination that is not active also
expire after the maximum age of the destination. If "Give up after" is `0`, the server
keeps each image until the destination gets it.

### Notifications

Set up SMTP (STARTTLS, SSL/TLS or no encryption) and Telegram in **Settings**. You can
turn on or off each event:

- camera offline, camera online again, image unchanged
- destination offline, destination available again
- placeholder not sent, images not sent
- data disk almost full

If a notification fails, the server tries again each 5 minutes for up to 24 hours. The
server sends a notification only when the state changes. A muted camera continues to
find outages, but it does not send notifications. Use the test buttons to make sure
that the notifications arrive.

## TLS and reverse proxy

Self-signed HTTPS is the default. When the self-signed certificate expires in less
than 30 days, the container makes a new one at startup. The container reads
certificates only at startup. This is also true in `custom` mode: after you renew a
custom certificate, restart the container. Webcam Manager shows a warning on the
dashboard and sends a notification 30 days before the certificate expires.

For production, use a reverse proxy for TLS. You can also bind the container to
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

For a sub-path, set `WCM_ROOT_PATH=/webcams`. The proxy must **remove** the prefix
before it sends the request to the app. In nginx, the slash at the end of
`proxy_pass` does this:

```nginx
location /webcams/ {
    proxy_pass http://127.0.0.1:8443/;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
}
```

Caddy: `handle_path /webcams/* { reverse_proxy 127.0.0.1:8443 }`.

If you keep the TLS of the app, use `https://127.0.0.1:8443`. Then turn off the
certificate check in the proxy, or add the self-signed certificate to the trust store
of the proxy.

## Operation

Use `scripts/install.sh` to install, update and roll back:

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

`scripts/update.sh` is an old wrapper around `scripts/install.sh --update`. Do not use
it for new installations. All scripts accept `--help`:

| Script | Purpose |
|---|---|
| `scripts/install.sh` | Install, update and roll back |
| `scripts/backup.sh` | Backup of the database and `.env` |
| `scripts/gen-certs.sh` | Make the self-signed certificate |
| `scripts/smoke-test.sh` | Start the image and check health and sign-in (`--build` for a local build) |
| `scripts/release.sh` | Set the version, make a tag and push a release |

`install.sh --update` does these steps:

1. It pulls the image of the new release while the old container continues to run.
2. It stops the container.
3. It makes an archive of the full `data/` folder (database, images, placeholder
   images) and `.env`.
4. It starts the new container and waits until it is healthy.

A rollback gets the previous image first. Then it restores the database, the images
and `.env`. The update stops the service for some time. This time increases with the
size of `data/`. For a very large cache, delete old images before the update.

The update shows `Installed: <version> -> target: <version>`. If the script cannot get
the release tags, it stops with an error. It does not install the current version
again. Correct the access to the repository, or use `--offline` to use the tags that
are in the checkout. If the target version is installed, the script does nothing
(`--force` installs again). The script does not install an older version unless you
select it with `--ref`.

The script writes recovery points to `recovery/update-<timestamp>/` next to `.env`
(mode `0700`). This folder is outside the `data/` volume, which the container can
write. Thus, a container that an attacker controls cannot put a "backup" there that a
later rollback runs on the host. The script also accepts older recovery points in
`data/backups/`. It checks them strictly and does not restore their `.env` copy.

After a good update, the script keeps only the newest three recovery points
(`WCM_KEEP_RECOVERY_POINTS`). It removes older recovery points and recovery points
that a rollback used. It also removes release images that the installation and the
remaining recovery points do not use. The script does not remove older recovery points
in `data/backups/`. Remove them manually.

### Container images and local builds

The default `docker-compose.yml` pulls `ghcr.io/reschcloud/webcam-manager:<version>`.
`install.sh` writes the installed release tag to `WCM_IMAGE` in `.env` and sets
`WCM_BUILD=0`. `--build` uses `webcam-manager:local` and `docker-compose.build.yml`.
This is for development (`--ref main --build`), forks, or refs without a published
image. The base Compose file does not build.

The container applies schema migrations at start. Before a migration, the app writes a
backup of the SQLite database to `data/backups/pre-migration-*.sqlite3`.

## Security

- The service encrypts the saved credentials of cameras and destinations and the
  notification tokens. It uses Fernet with a key from HKDF. The SQLite file alone does
  not give the credentials. Back up `.env` together with the database.
- The service **does not start** with default or short secrets or with the default
  admin password. Use `install.sh`, or set a `WCM_SECRET_KEY` with 32 or more
  characters and a strong admin password. `WCM_ALLOW_INSECURE_DEFAULTS=true` is only
  for local development.
- There is one admin account. Sign-in needs only its password. Use
  `WCM_ADMIN_PASSWORD_HASH`, not a password in plain text. Each session contains `WCM_SESSION_VERSION`. If you change it, all sessions
  stop.
- The dashboard and the newest image of each camera are public (read only). Without
  sign-in, the dashboard does not show error details, events or the free disk space.
  Do not expose the service if the camera images must stay private.
- The service accepts 5 sign-in attempts for each client IP in each minute. It trusts
  forwarding headers only from `WCM_TRUSTED_PROXIES`. It uses the rightmost address
  that it does not trust.
- Each POST request has a CSRF token. The service uses a strict CSP and an `HttpOnly`
  and `SameSite` session cookie.
- The HTTP libraries log only at WARNING level. A log filter hides query values and
  Telegram bot tokens. SMTP with TLS checks the server certificate. SMTP without
  encryption cannot use authentication.
- The service follows a camera redirect only to the same origin. It never changes from
  HTTPS to HTTP. Thus, it does not send credentials to a different host.
- SSH host keys are strict by default. You can turn this off for each destination.
- The installer makes `.env`, backups and keys with mode `0600`. It does not show the
  admin password in the terminal.
- The container process runs as `WCM_PUID:WCM_PGID` (default 1000). The container
  corrects the owner of the volumes at start. It does not do a recursive `chown` at
  each start.
- Only the admin can use the test functions for cameras and destinations. These
  functions can connect to internal networks. This is necessary for their function.

### Network access

The container can connect to each host that you set as a camera or a destination. It
also connects to SMTP and Telegram for notifications and for email and Telegram
destinations. In sensitive networks, limit the access of the container with a
firewall. Permit only the necessary cameras, NAS or SSH servers and notification
services. Block management networks and cloud metadata addresses. This decreases the
damage if an attacker gets an admin session.

Some servers cannot replace a file during a rename. For these servers, turn off *Send
to a temporary file first*. If a rename fails, the app does not delete the last good
file on the server.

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

Optional protocol tests with real servers:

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

| Problem | Cause and remedy |
|---|---|
| After sign-in, the login page shows again. | `WCM_COOKIE_SECURE=true` with plain HTTP. Use HTTPS, or set it to `false` for local development. |
| FTPS connects, but the files do not arrive. | Use passive mode. The service already uses the TLS session again. For implicit FTPS, select implicit TLS and port 990. |
| The SSH host key is not correct. | First make sure that the server is correct. Then reset the kept key on the destination page. |
| SCP fails on a restricted server. | Turn off *Send to a temporary file first*. The server must permit `mkdir` through the shell. |
| The camera sends HTTP 200, but no image. | The image check refuses HTML and login pages. Examine the authentication of the camera. |
| The container is not healthy. | Run `docker compose logs webcam-manager`. Usual causes are ports, certificate paths and volume permissions. |

## Releases

A tag `vX.Y.Z` starts `.github/workflows/release.yml`. The workflow makes a GitHub
release from `docs/release-notes/<version>.md`. It also publishes a multi-arch image to
GHCR (`ghcr.io/reschcloud/webcam-manager`).

```bash
./scripts/release.sh <major.minor.patch>
```

The script needs a clean worktree and a release notes file. It sets the version in
`app/__init__.py` and `pyproject.toml` and makes a commit if necessary. Then it makes
an annotated tag and pushes it. The release notes are in English. The notes of older
releases stay in German.

## License

European Union Public Licence v1.2 only (`EUPL-1.2`), see [`LICENSE`](LICENSE).
EUPL-1.2 is a copyleft licence. If you distribute or communicate the work or a changed
version, the source must stay available under the EUPL or a compatible licence from
its appendix. The source is at <https://github.com/reschcloud/webcam-manager>. The
footer of the web GUI has a link to it.

The audit of the dependency licences is in [`docs/licensing.md`](docs/licensing.md).
