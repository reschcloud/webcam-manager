# Webcam Manager

Webcam Manager is a Docker service that you operate on your own server. It gets still
images from HTTP(S) webcams on a schedule and keeps a local copy of each image. It
sends the images to destinations: FTPS, SFTP or SCP servers, email or Telegram. It
also monitors the cameras and the destinations. You set up and monitor all functions
in a web GUI. A password protects the GUI.

![Webcam Manager dashboard with camera previews, status and recent events](docs/screenshots/dashboard.png)

## Quickstart

You need a Linux server (amd64 or arm64) with Docker and the Compose plugin. If Docker is
missing, the script offers to install it.

```sh
curl -fsSL https://raw.githubusercontent.com/reschcloud/webcam-manager/main/setup.sh | sh
```

The script creates the folder `webcam-manager`, generates `.env` with random secrets,
asks for the time zone, the server name for the certificate and the GUI password (or makes
a random one), starts the latest release and shows the address. The password is in `.env`
as `WCM_ADMIN_PASSWORD`; to change it, edit it there and run `docker compose up -d`.

Open `https://<server>:8443/` and accept the warning about the self-signed certificate.
The dashboard is visible without sign-in. To change the configuration, select **Sign in**
and type the password. There is no user name.

## Update

In the installation folder:

```sh
./setup.sh update
```

After sign-in, the footer shows when a new release exists (checked once a day). Before an
update, `setup.sh` shows the upgrade notes and makes a backup; if something goes wrong,
`./setup.sh rollback` returns to the previous version and its data.

### From 0.6 and older (git checkout)

Up to 0.6, an installation was a git checkout with `scripts/install.sh`. Move it once,
inside the checkout:

```sh
git fetch --tags && git checkout v0.7.0
./scripts/migrate-to-setup.sh
```

The script keeps the folder path, the data, the secrets and the admin password, makes a
backup before it moves anything and puts everything back if the new version does not
start. The old checkout stays next to it as `<folder>.git-checkout`; delete it once
everything works. From then on: `./setup.sh update`.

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
- A note in the footer when a newer release is on GitHub (once a day; can be switched
  off).
- GUI in German and English; it follows the browser language, or the choice in
  Settings → Appearance.
- A calm light and dark design (Auto / Light / Dark in Settings → Appearance). Help text
  is on the page, not only in tooltips.
- Self-signed HTTPS as default, or plain HTTP behind a TLS reverse proxy.
- Sign-in with one password and, if you want, with [passkeys](#passkeys).
- One script for install, update, rollback and backup.

## Configuration

All settings are in `.env`; [`.env.example`](.env.example) explains each one. After a
change: `docker compose up -d`.

| Variable | Default | Purpose |
|---|---|---|
| `WCM_VERSION` | set by `setup.sh` | Installed release. |
| `WCM_BIND` | `0.0.0.0` in `.env.example` | Published address. `127.0.0.1` for a reverse proxy on the same server, and when the line is missing. |
| `WCM_PORT` | `8443` | Published port. |
| `WCM_TZ` | `UTC` | Time zone for file names, active hours and the GUI. The database keeps UTC. |
| `WCM_UPDATE_CHECK` | `true` | Asks GitHub once a day for a newer release. `false` switches it off, also in the GUI. |
| `WCM_SECRET_KEY` | random | Encrypts saved credentials and signs sessions. If you change it, the service cannot read the saved secrets. |
| `WCM_SECRET_KEY_PREVIOUS` | empty | Old key for decryption only, during a key rotation. |
| `WCM_ADMIN_PASSWORD` | set by `setup.sh` | GUI password, at least 12 characters. Read at each start; a change signs everyone out. |
| `WCM_SESSION_VERSION` | `1` | If you change it, all sessions stop. |
| `WCM_SESSION_MAX_AGE` | `43200` | Lifetime of a sign-in in seconds (12 hours). |
| `WCM_REMEMBER_MAX_AGE` | `2592000` | Lifetime with "Stay signed in" checked, in seconds (30 days). |
| `WCM_TLS` | `self-signed` | `self-signed`, `custom` or `off` (plain HTTP behind a reverse proxy). |
| `WCM_SSL_CERTFILE` / `WCM_SSL_KEYFILE` | `/data/certs/server.crt\|key` | Certificate paths in the container (`data/certs/` on the host). |
| `WCM_CERT_HOST` | asked by `setup.sh` | Host name in the generated certificate. |
| `WCM_TLS_SAN` | empty | More SAN entries. Example: `DNS:cams.example.com,IP:192.168.1.10`. |
| `WCM_KNOWN_HOSTS` | empty | Optional `known_hosts` file for strict SSH host key checks. |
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
| `WCM_ALLOW_INSECURE_DEFAULTS` | `false` | Only for local development. Without it, the service does not start with default or short secrets. |

`data/` contains everything that must be kept: the SQLite database, the images, the
placeholder images and the certificates (`data/certs/`). The container mounts only this
folder.

## Use the GUI

### Passkeys

In **Settings → Passkeys**, you can add passkeys to sign in without the password: with Face
ID, a fingerprint, the PIN of the device or a password manager. The password from `.env`
always works.

- Passkeys need HTTPS with a certificate that the device trusts, and a domain name. With the
  self-signed certificate or an IP address they usually do not work. Use a
  [reverse proxy](#tls-and-reverse-proxy) with a valid certificate.
- A passkey is valid only for the domain where you added it.
- If you delete a passkey, other devices that used it to sign in are signed out.
- A new password does not delete passkeys. Delete the passkeys of lost devices in Settings.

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

Telegram messages show a status emoji before the text (`❌` error, `⚠️` warning, `✅`
recovered, `ℹ️` test), followed by the timestamp. If a notification fails, the server
tries again each 5 minutes for up to 24 hours. The server sends a notification only when
the state changes. A muted camera continues to find outages, but it does not send
notifications. Use the test buttons to make sure that the notifications arrive.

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
WCM_TLS=off
WCM_BIND=127.0.0.1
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

### Commands

```sh
./setup.sh status          # containers, health, installed and latest version
./setup.sh update [X.Y.Z]  # update to the latest or a given release
./setup.sh rollback        # previous version and the data from before the last update
./setup.sh backup          # backup of data/, .env and compose.yaml into backups/
./setup.sh help
```

Without the script:

```sh
# in .env: WCM_VERSION=X.Y.Z
docker compose pull && docker compose up -d
```

Local changes to the compose setup go into `compose.override.yaml`; updates never touch it.

An update first archives `data/`, `.env` and the compose files into `backups/` (the container
is stopped while the archive is written), then pulls the new image while the old
container runs again, starts the new version and waits until it is healthy. If the image
cannot be loaded, the old version keeps running and nothing changes. If the new version does not
become healthy, `setup.sh` offers to roll back. The pause grows with the size of `data/`; for a
very large cache, delete old images before the update. `setup.sh` keeps the newest three
automatic backups.

The container applies schema migrations at start. Before a migration, the app also writes
a copy of the SQLite database to `data/backups/pre-migration-*.sqlite3`.

### Backup and restore

`./setup.sh backup` writes `backups/webcam-manager-<timestamp>.tar.gz` with `data/`, `.env`,
`compose.yaml` and `compose.override.yaml`; the container is stopped while the archive is written. Copy it to
another system as well: without `.env` (the secret key) the saved credentials cannot be
read. Restore on a new server: install, stop with `docker compose down`, unpack the
archive in the installation folder as root (`sudo tar xzpf …`, so that the files keep
their owner), start with `docker compose up -d`.

### Troubleshooting

```sh
./setup.sh status
docker compose logs --tail 100 app
```

## Security

- The service encrypts the saved credentials of cameras and destinations and the
  notification tokens. It uses Fernet with a key from HKDF. The SQLite file alone does
  not give the credentials. Back up `.env` together with the database.
- The service **does not start** with default or short secrets or with the default
  admin password. Use `setup.sh`, or set a `WCM_SECRET_KEY` with 32 or more
  characters and a strong admin password. `WCM_ALLOW_INSECURE_DEFAULTS=true` is only
  for local development.
- There is one admin account without a user name; its password is
  `WCM_ADMIN_PASSWORD` in `.env`. Passkeys are optional. If you change the password, all
  sessions stop, but the passkeys stay; the same
  happens when you change `WCM_SESSION_VERSION`. A session ends after 12 hours unless
  the user checks *Stay signed in*; then it lasts 30 days (both configurable, see the
  table above).
- The dashboard and the newest image of each camera are public (read only). Without
  sign-in, the dashboard does not show error details, events or the free disk space.
  Do not expose the service if the camera images must stay private.
- The service accepts 5 sign-in attempts (password or passkey) for each client IP in each minute. It trusts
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
- `setup.sh` makes `.env` and the backups with mode `0600`. `.env` holds the admin
  password in plain text and `WCM_SECRET_KEY`: treat it like a password.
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

Instructions for development and for coding agents are in [AGENTS.md](AGENTS.md),
decisions with their reasons in [docs/adr/](docs/adr/README.md), the functional
specification in [docs/spec.md](docs/spec.md).

```sh
git clone https://github.com/reschcloud/webcam-manager.git
cd webcam-manager
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# local HTTP instance (no scheduler, data under ./data)
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret WCM_COOKIE_SECURE=false \
WCM_TLS=off WCM_SCHEDULER_ENABLED=false WCM_UPDATE_CHECK=false \
WCM_ALLOW_INSECURE_DEFAULTS=true .venv/bin/uvicorn app.main:app --reload --port 8000

.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pyright && .venv/bin/pytest
```

Local container build (version `dev`; `.env` needs a `WCM_VERSION` value):

```sh
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

Optional protocol tests with real servers:

```sh
docker compose -f compose.test.yaml up -d
WCM_TEST_SFTP_PORT=2222 WCM_TEST_SCP_PORT=2223 .venv/bin/pytest -m protocol
docker compose -f compose.test.yaml down
```

Key rotation:

```sh
# run inside the container (docker compose exec app …); the new key (at least 32
# characters) is read from a prompt, or from stdin with --stdin
python -m app.cli rotate-key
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
| The container is not healthy. | Run `docker compose logs app`. Usual causes are ports, certificate paths and volume permissions. |

## Releases

`./scripts/release.sh X.Y.Z` needs a clean worktree and `docs/release-notes/vX.Y.Z.md`
with an `## Upgrade notes` section. It sets the version, commits, tags and pushes. The
tag starts `.github/workflows/release.yml`: tests, the multi-arch image
`ghcr.io/reschcloud/webcam-manager` (tags `X.Y.Z`, `X.Y`, `X`, `latest`), then the GitHub
release with the notes.

## License

Webcam Manager is licensed under the [European Union Public Licence 1.2](LICENSE)
(EUPL-1.2). Third-party components and their licenses are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
