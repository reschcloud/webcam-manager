# Webcam Manager – Implementation Plan

Status: implemented (0.1). Deviations and deferred items are listed in section 22.
All code, comments, UI copy, README, ADRs and AGENTS.md are written in English.
Timestamps are stored in UTC; filenames and the GUI use the configured timezone (`WCM_TZ`).

## 1. Overview

Webcam Manager is a single-container, self-hosted service that:

1. fetches still images from HTTP(S) webcams on a wall-clock-aligned schedule,
2. validates and caches them locally, renaming them via templates,
3. queues them and uploads them **in batches** to one or more remote servers over
   FTPS, SFTP or SCP, onto per-camera custom paths,
4. detects camera outages and places a fallback image on the remote servers,
5. detects failing upload destinations as well,
6. sends email and/or Telegram notifications on state transitions,
7. exposes a password-protected web GUI with configuration and availability/transfer stats.

Default deployment is HTTPS with a generated self-signed certificate. A TLS-terminating
reverse proxy is the recommended production setup.

## 2. Locked decisions (defaults)

| Topic | Decision |
|---|---|
| Repository URL | No hard-coded URL. `scripts/install.sh` uses `WCM_REPO_URL` when not run inside a checkout. Repo is initialized locally with `git init`. |
| Releases | Updates track **release tags** (`vX.Y.Z`) by default; `--ref <branch\|tag>` overrides. |
| "Bundled" upload | Interpreted as: persistent transfer queue, **one connection per destination per run** delivering all pending files. Upload mode per destination: `immediate` (debounced) or `interval`. Archive bundles (zip/tar) are out of scope. |
| FTPS | Explicit (`AUTH TLS`, port 21) **and** implicit (port 990). Field `ftps_mode`. |
| SSH host keys | Default **strict mode**: configured `known_hosts` entries are enforced; an unknown host is pinned on first successful connect, later mismatches reject the connection. GUI shows the fingerprint and offers "reset". |
| Fallback timing | Fallback images are placed only once a camera is **offline** (failure threshold reached), never on a single transient failure. |
| Timezone | `WCM_TZ` (IANA name). `install.sh` proposes the host timezone; fallback `UTC`. |
| Schema evolution | **Alembic from day one**, `alembic upgrade head` on startup after an automatic DB backup. |
| Worker model | Exactly one Uvicorn worker per container. |
| Retention | Snapshot files 30 days, raw snapshot/transfer rows 30 days, events 90 days, hourly stats 400 days. `0` disables. Optional total cache quota. |
| UI language | English. |
| License | EUPL-1.2. |

## 3. Technology

- Python 3.12 in the image (CI also tests 3.13). Host dev Python may be newer; use a venv.
- FastAPI, Uvicorn (single worker, `--proxy-headers` with explicit trusted proxies), Jinja2.
- SQLAlchemy 2.0 + SQLite (WAL, `foreign_keys=ON`, `busy_timeout=5000`), Alembic.
- APScheduler 3.x `AsyncIOScheduler`.
- `httpx` for camera fetches, Telegram and connectivity tests.
- Pillow for validation, optional conversion, and generated fallback images.
- `ftplib.FTP_TLS` (+ implicit-TLS subclass), `paramiko`, `scp`.
- `smtplib` for mail (modes: STARTTLS, SSL/TLS, plain).
- `cryptography`: HKDF-derived keys, `MultiFernet` for secret rotation.
- `tzdata` as a Python dependency (slim images may lack zoneinfo data).
- No frontend build step, no CDN assets; charts as inline SVG.

## 4. Architecture

```text
app/
  main.py            FastAPI app, middleware, lifespan (migrate, start workers)
  config.py          WCM_* settings                              [draft, needs update]
  db.py              engine, sessions, SQLite pragmas            [draft, needs update]
  models.py          ORM models (section 5)
  migrations/        Alembic env + versions
  crypto.py          HKDF + MultiFernet secret handling          [draft, needs update]
  imaging.py         validation, conversion, placeholders        [draft, needs update]
  util.py            templating, path safety, formatting         [draft, needs update]
  timeslots.py       slot computation, timezone handling
  appsettings.py     typed access to the Setting table
  camera.py          HTTP auth building + snapshot fetch
  storage.py         local layout, atomic writes, retention, quota
  transfers/
    queue.py         enqueue, claim, backoff, supersede, crash recovery
    worker.py        per-destination worker loop (batching)
    ftps.py, sftp.py, scp.py   protocol clients behind one interface
  notify.py          SMTP and Telegram delivery
  scheduler.py       capture jobs, state machines, cleanup, rollups
  stats.py           dashboard aggregates from hourly rollups
  backup.py          online SQLite backup (`python -m app.backup`)
  web/               auth, dashboard, cameras, destinations, events, settings, common
  templates/, static/
adr/                 0001 … 0014
scripts/             install.sh (install/update/rollback), update.sh (wrapper), backup.sh,
                     gen-certs.sh, entrypoint.sh, smoke-test.sh
tests/               unit, integration (mocked), protocol (docker, opt-in)
Dockerfile, docker-compose.yml, docker-compose.test.yml, .env.example, README.md, AGENTS.md
```

### Process model

- API, capture scheduler and transfer workers share one process and one SQLite DB.
- **No network I/O inside an open DB transaction.** Transactions are short and only
  record results.
- Camera fetches are async, limited by a global fetch semaphore (default 8).
- Blocking protocol clients run via `asyncio.to_thread`. One worker per destination
  (never parallel connections to the same server), global connection limit (default 4).
- Per-camera capture jobs: `max_instances=1`, `coalesce=True`, `misfire_grace_time`
  = half the interval.
- Jobs and workers are rebuilt from the DB on startup; no persistent APScheduler store.
- Graceful shutdown: stop capture jobs, let in-flight transfers finish (max 20 s),
  `in_progress` transfers are reset to `pending` on next start.

## 5. Data model

### Camera
`id, name (unique), url, auth_type (none|basic|digest|bearer|query|header),
username, password_enc, token_enc, auth_param_name (header or query name),
extra_headers (JSON, non-secret), verify_tls, timeout_seconds, interval_seconds,
offset_seconds, random_offset_seconds, active_from, active_until (local time, nullable),
enabled, muted,
failure_threshold, recovery_threshold, stale_threshold (0 = off),
local_filename_template, fallback_mode (off|once|every_slot), fallback_image
(stored file under data/fallback/, nullable = generated), keep_local_after_upload,
state: consecutive_failures, consecutive_successes, is_offline, is_stale,
last_attempt_at, last_success_at, last_error, last_sha256, identical_count,
created_at, updated_at`

The legacy `url`/interval/offset/random/active/local-template fields mirror the first
enabled parameter set. A camera without variants uses those fields as one implicit set.

### CameraVariant (parameter set)
`id, camera_id, name, url, interval_seconds, offset_seconds,
random_offset_seconds, active_from, active_until (local time, nullable),
local_filename_template, archive_filename_template (nullable override),
latest_filename (nullable override), enabled, created_at, updated_at`

The stored `url` is composed from the camera-level protocol/IP and the set's
path/parameters. The form edits only the path per set; protocol and host live on the
camera. Validation: at least one enabled set, each name unique per camera,
`timeout_seconds < interval_seconds`, interval ≥ 10 s, offset < interval,
random offset < interval, and every set URL shares the camera origin. The form edits
the interval in minutes. Up to three sets per camera; disabled sets are kept but do not
schedule or upload.

### Destination
`id, name (unique), protocol (ftps|sftp|scp), ftps_mode (explicit|implicit),
host, port, username, auth_type (password|key), password_enc, private_key_enc,
key_passphrase_enc, base_dir, passive, verify_tls, strict_host_key,
host_key_fingerprint, atomic_upload, upload_mode (immediate|interval),
upload_interval_seconds, max_batch_size, max_attempts, max_age_hours,
failure_threshold, state: consecutive_failures, is_offline, last_success_at,
last_error, enabled, created_at, updated_at`

### CameraDestination (association object, replaces a plain m:n table)
`camera_id, destination_id, enabled, remote_dir_template, archive_filename_template
(nullable = no archive copy), latest_filename (nullable, e.g. "current.jpg")`

This gives every camera its own custom path on each server and allows both
a timestamped archive and a fixed "latest" file.

### Snapshot (one row per attempted slot)
`id, camera_id, variant_id (nullable), slot_at (UTC), captured_at,
trigger (scheduled|manual), status (ok|failed|stale), duration_ms, size_bytes, sha256,
local_path (nullable after cleanup), error`

### Transfer (persistent queue)
`id, snapshot_id, destination_id, kind (archive|latest|fallback_archive|fallback_latest),
remote_path, status (pending|in_progress|ok|failed|expired|superseded), attempts,
next_attempt_at, size_bytes, duration_ms, error, created_at, finished_at`

Fallback transfers have no local file; the placeholder is rendered at upload time
from camera name + `slot_at`, so no fallback files accumulate locally.

### Event
`id, camera_id (nullable), destination_id (nullable), kind (camera_offline,
camera_recovery, camera_stale, destination_offline, destination_recovery,
fallback_failed, notification_failed, error), message, notified, created_at`

### Rollups
`camera_stats_hourly(camera_id, hour, attempts, ok, failed, stale, avg_duration_ms)`
`destination_stats_hourly(destination_id, hour, ok, failed, bytes)`
Upserted in the same short transaction as the raw row. Dashboard reads rollups only,
so stats survive raw-row retention and stay fast.

### Setting
`key (PK), value` – SMTP, Telegram, notification toggles, retention, quota.

Indices: `snapshots(camera_id, slot_at)`, `transfers(destination_id, status,
next_attempt_at)`, `transfers(snapshot_id)`, `events(created_at)`.
Deletes cascade for snapshots/transfers/links; event references are set to NULL.

## 6. Time slots and templates

- Slots are aligned to wall-clock boundaries per parameter set:
  `slot_at = floor((now - offset) / interval) * interval + offset` (e.g. every 5 min at
  :00, :05, …). A fixed `offset_seconds` staggers cameras; an optional
  `random_offset_seconds` adds a per-capture random delay after the slot without
  changing `slot_at` or filenames. Each enabled set has its own scheduler job.
- **All filenames are rendered from `slot_at`, not from the actual fetch time.** This
  makes the "expected filename" of a missed slot deterministic for fallback uploads
  and keeps names stable when fetches are slow.
- Templates are rendered in `WCM_TZ`. Placeholders: `camera`, `camera_slug`,
  `destination`, `destination_slug`, `timestamp` (aware, local), `utc`, `date`,
  `time`, `ext`. Unknown placeholders are validation errors (checked when saving).
- DST: default templates include `%z`-free local time; documented that the repeated
  hour in autumn can collide. `{utc:...}` is offered for collision-free names.
- Defaults:
  - local: `{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg`
  - remote dir: `{camera_slug}` (relative to destination `base_dir`)
  - archive: `{camera_slug}_{timestamp:%Y%m%d-%H%M%S}.jpg`
  - latest: `current.jpg`
- Remote paths: `base_dir` absolute; rendered parts relative, no `..`, filename must be
  a basename. Local paths are confined to the snapshot root via `safe_join`.
- Active hours: outside `active_from`–`active_until` no capture, no failure counting,
  no alarm (e.g. night-time cameras). Ranges across midnight are allowed.

## 7. Capture pipeline

### Success path

1. Job computes `slot_at`; skips when outside active hours.
2. Load a detached config snapshot of camera + links; close session.
3. Fetch with timeout, redirects, `User-Agent: webcam-manager/<version>`, extra headers,
   auth, TLS option, streamed with a hard size limit (25 MB).
4. Validate with Pillow (`MAX_IMAGE_PIXELS` 50 MP). **JPEG input is kept byte-for-byte**
   (no quality loss, EXIF preserved); other formats are converted to JPEG.
   HTML/error pages with 200 status are rejected.
5. Stale detection (optional): identical SHA-256 for `stale_threshold` consecutive
   slots marks the camera stale (frozen image) and emits an event.
6. Write atomically to the local cache (`.part` + `os.replace`).
7. Short transaction: snapshot row, camera state, rollup, `pending` transfers for each
   enabled link (archive and/or latest), recovery event after `recovery_threshold`
   successes. A camera without destinations still captures and caches locally; no
   transfers are queued. Commit.
8. Wake the affected destination workers; send notifications after commit.

### Failure path

1. Short transaction: snapshot `failed`, counters, rollup, `last_error`.
2. Threshold reached and not yet offline → `is_offline`, `camera_offline` event.
3. While offline and `fallback_mode != off`, enqueue fallback transfers for the slot:
   - `every_slot`: `fallback_latest` plus `fallback_archive` under the archive filename
     the real image would have had,
   - `once`: only at the offline transition, `fallback_latest` only.
   Default: `once` when a latest file is configured, otherwise `every_slot`.
4. Wake workers; notify after commit (unless camera is muted).

## 8. Transfer queue and batched uploads

- Destination worker wakes on signal (`immediate`, debounced 3 s so images of several
  cameras in the same slot share one connection) or on its interval.
- Claim due `pending` transfers (`next_attempt_at <= now`), oldest first, up to
  `max_batch_size`, mark `in_progress`, commit.
- **Supersede**: for the same `remote_path` only the newest `latest`/`fallback_latest`
  item is uploaded; older ones become `superseded` (important after outages).
  Archive items are always delivered in order; latest items last.
- Open **one** connection, ensure directories (cached per batch), upload each item,
  close. A connection error aborts the batch and reschedules remaining items.
- Result transaction: transfer states, destination state machine, rollups, events.
- Backoff: 30 s, 2 min, 10 min, 30 min, then hourly; `failed` after `max_attempts`
  (default 10), `expired` after `max_age_hours` (default 24).
- Destination offline/recovery events and notifications with their own threshold.
- Local files are deleted only when no `pending`/`in_progress` transfer references
  them; `keep_local_after_upload=false` deletes as soon as all transfers are final.

### Protocol details

- **FTPS**: explicit or implicit TLS, `PROT P`, passive by default, UTF-8, recursive
  mkdir, TLS session reuse for the data channel (required by many vsftpd/ProFTPD
  setups), certificate verification optional per destination.
- **SFTP**: password or key (RSA/ECDSA/Ed25519, passphrase), recursive mkdir, `putfo`.
- **SCP**: password or key. Directories via `mkdir -p` and rename via `mv -f` over an
  SSH exec channel (no SFTP dependency, works on SCP-only servers). If no shell is
  available, `atomic_upload` must be disabled; GUI test reports this.
- **Atomic write**: upload as `.<name>.wcm-part`, then rename. If the server refuses to
  overwrite on rename (some FTP servers), delete-then-rename with a logged warning.
  `atomic_upload=false` uploads directly for hosts that forbid dotfiles/renames.
- Orphaned remote temp files from crashes are removed when the same directory is
  next written.
- Credentials are decrypted immediately before connecting and never logged.

## 9. Notifications

- Channels: SMTP (multiple recipients, STARTTLS/SSL/plain) and Telegram (bot token,
  multiple chat IDs, HTML parse mode with escaping).
- Triggers: camera offline/recovery, camera stale, destination offline/recovery,
  fallback upload failure. Each toggleable. Only on state transitions.
- Per-camera `muted` flag (maintenance) suppresses notifications, not detection.
- Delivery: 3 in-task retries with backoff; final failure → `notification_failed`
  event and `notified=false`.
- "Send test notification" button per channel in the settings page.
- Messages contain names, local + UTC time, redacted error; never credentials or
  URLs with embedded credentials.

## 10. Web GUI

- Login, logout; single admin from env (`WCM_ADMIN_PASSWORD` or
  `WCM_ADMIN_PASSWORD_HASH`, PBKDF2/scrypt format, preferred).
- Dashboard: online/offline/stale counts, availability 24 h / 7 d / 30 d per camera,
  upload success rate and volume per destination, queue length, oldest pending item,
  free disk space with warning < 1 GB, recent events, next runs, latest thumbnail
  per camera (served from an authenticated route).
- Cameras: list with latest-snapshot thumbnails, create, edit with preview, duplicate,
  delete, enable/disable, mute, "test now" / "capture now" (manual trigger, shows image
  + timing, excluded from stats), link editor for destinations with live template
  preview. The camera form has *Camera* and up to three collapsible *Parameter sets*
  (each with URL, schedule, active hours and filenames), plus destinations and
  monitoring. The destination editor always shows resolved archive/current paths for
  every enabled set. An unsaved set can be tested from the form. Cameras can be created
  and previewed without any destination.
- Destinations: CRUD, "test connection" (connect, mkdir, write + rename + delete
  a test file), fingerprint display/reset, queue view, "retry failed".
- Events: list with filters, clear.
- Settings: notifications, retention, quota, fallback image upload.
- Secret fields are write-only ("leave blank to keep"); stored state is shown only as
  "set/not set".
- Non-obvious settings use concise inline help. Light mode uses raised, clearly
  separated tiles; hover-only tooltips are avoided.
- On small screens tables hide secondary columns and keep primary state plus grouped
  actions visible. Repeated actions carry accessible names; navigation marks the
  current page with `aria-current`.
- All URLs built with `url_for` so `WCM_ROOT_PATH` (sub-path behind proxy) works.

## 11. Security

- Key separation: HKDF from `WCM_SECRET_KEY` → separate keys for session signing and
  secret encryption. `WCM_SECRET_KEY_PREVIOUS` enables rotation via `MultiFernet`;
  a CLI command re-encrypts all secrets with the new key.
- Wrong key → clear startup error for affected entries, never silent empty credentials.
- Startup warning (and dashboard banner) for default secrets/passwords.
- Session cookie: `HttpOnly`, `SameSite=Lax`, `Secure` (configurable), session cleared
  on login; CSRF token on every POST.
- Login rate limit 5/min per client IP; client IP taken from `X-Forwarded-For` only if
  the peer is in `WCM_TRUSTED_PROXIES` (otherwise a proxy would lock everyone out or
  allow spoofing).
- Headers: CSP `default-src 'self'`, `X-Frame-Options: DENY`, `nosniff`,
  `Referrer-Policy: same-origin`; HSTS only documented for the proxy.
- Admin-only test endpoints can reach internal networks (inherent to the feature);
  documented, no SSRF filter.
- Container runs as `PUID`/`PGID` (default 1000) via `setpriv`; entrypoint only fixes
  ownership of the top-level dirs, not a recursive `chown` on every start.
- Snapshot images in the GUI are served only through authenticated routes.

## 12. TLS and reverse proxy

- `WCM_TLS_MODE = self-signed | custom | off`.
  - `self-signed` (default): entrypoint generates a cert with SAN (hostname, IPs,
    `WCM_TLS_SAN` extras), 825 days, warns when < 30 days remain and regenerates if
    expired.
  - `custom`: user-provided cert/key paths.
  - `off`: plain HTTP, only for a proxy on the same host/network; Compose binds to
    `127.0.0.1` in that case.
- README provides Caddy and nginx examples (forwarded headers, HSTS, sub-path).

## 13. Docker and deployment

- `Dockerfile`: `python:3.12-slim`, multi-arch build (amd64, arm64 – Raspberry Pi),
  `openssl`, `util-linux`, `fonts-dejavu-core`, non-root runtime user.
- Healthcheck via Python one-liner (no curl in slim image), `-k`-equivalent for the
  self-signed cert; `/healthz` checks DB and scheduler/worker liveness.
- `docker-compose.yml`: `./data:/data`, `./certs:/certs`, `env_file: .env`,
  `restart: unless-stopped`, `stop_grace_period: 30s`, log rotation (10 MB × 3),
  configurable publish address/port.
- Pushing a `v*` tag publishes a multi-arch image to GHCR through the release
  workflow. The default Compose setup and `install.sh` pull that image; local builds
  use `docker-compose.build.yml` / `install.sh --build`.
- Release notes are mandatory and written in English; notes for releases before 0.1.9
  remain in German.

## 14. Install, update, backup

- `install.sh`: one entry point for install and update. Without an action flag it
  installs a checkout without `.env` and updates one with `.env`; `--install`,
  `--update` and `--rollback` select a mode explicitly. Preflight (docker, compose v2,
  git, free port, disk), uses the current checkout or clones `WCM_REPO_URL`, checks out
  the latest release tag, pulls the matching GHCR image, creates `.env` with random
  `WCM_SECRET_KEY` and admin password (hash), proposes `WCM_TZ`, generates certs,
  starts, waits for health, prints URL and credentials once. `--build` builds from the
  checkout instead of pulling.
- `install.sh --update [--ref X]`: clean-checkout check, fetch tags, record current
  commit/image, checkout target, pull or build the target image, stop the container,
  archive the complete `data/` directory and `.env` (`update.sh` remains a deprecated
  wrapper), write the image pin, restart, wait for health. On failure prints
  `install.sh --rollback` (previous commit + image + full data restore).
- `--rollback` fetches the previous image before stopping the service, then restores
  commit, `data/` and `.env`; older backups without image metadata fall back to the
  version in the checked-out `app/__init__.py`.
- Migrations run on container start (`alembic upgrade head`), after an automatic
  pre-migration backup when a migration is pending.
- `backup.sh`: DB (online), `.env`, optional snapshots, timestamped archive; restore
  procedure documented. Warns that `.env` contains the key needed to decrypt secrets.
- Config export/import (JSON, secrets optional and encrypted) is a later addition.

## 15. ADRs

Written in phase 0 from this plan; updated whenever a decision changes.

1. `0001-record-architecture-decisions.md`
2. `0002-python-fastapi-server-rendered-ui.md`
3. `0003-sqlite-and-single-instance-deployment.md`
4. `0004-in-process-scheduler-single-worker.md`
5. `0005-camera-fetch-auth-and-image-handling.md`
6. `0006-persistent-transfer-queue-and-batching.md`
7. `0007-transfer-protocols-and-atomic-writes.md`
8. `0008-failure-detection-fallback-and-notifications.md`
9. `0009-secrets-and-admin-authentication.md`
10. `0010-tls-modes-and-reverse-proxy.md`
11. `0011-time-slots-timezones-and-templates.md`
12. `0012-local-cache-retention-and-stats-rollups.md`
13. `0013-install-update-releases-and-migrations.md`
14. `0014-testing-and-ci.md`
15. `0015-calm-dashboard-visual-language.md`
16. `0016-release-tags-and-ghcr-images.md`
17. `0017-agpl-3-0-only-license.md`
18. `0018-security-and-recovery-hardening.md`
19. `0019-vendor-snapshot-url-presets.md`
20. `0020-eupl-1-2-license.md`
21. `0021-cameras-without-destinations.md`
22. `0022-pull-prebuilt-images-from-ghcr.md`
23. `0023-simplified-camera-form.md`
24. `0024-ssh-host-key-first-use-pinning.md`
25. `0025-camera-parameter-sets.md`

Format: status, context, decision, consequences, alternatives considered.

## 16. Testing and CI

Tests are written **with each phase**, not at the end.

- Unit: templates/placeholders/traversal, slot alignment incl. DST and offsets,
  active hours across midnight, crypto roundtrip/rotation/wrong key, JPEG passthrough vs.
  conversion, rejection of HTML/oversized/bomb images, placeholder generation, auth
  building for all types, backoff/supersede logic, state machines (offline, recovery
  threshold, stale, destination offline).
- Integration (mocked, fast): `httpx.MockTransport` camera scenarios, full pipeline with
  a fake uploader on a temp data dir, crash recovery of `in_progress` items, retention
  never deleting files with pending transfers, Alembic `upgrade head` + `alembic check`.
- Protocol (opt-in, `pytest -m protocol`, `docker-compose.test.yml`): real SFTP
  (atmoz/sftp, password + key), FTPS explicit/implicit (vsftpd or pure-ftpd with TLS),
  SCP via the SSH container, plus a fake camera server with basic/digest auth.
- Web: route rendering, CSRF rejection, login rate limit with/without trusted proxy,
  write-only secrets.
- CI (`.github/workflows/ci.yml`): ruff, pyright, pytest (3.12, 3.13); separate job for
  protocol tests; docker build; tagged releases build multi-arch images.
- `scripts/smoke-test.sh`: compose up, wait for `/healthz`, fetch login page.

## 17. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Two workers duplicate captures | Single worker enforced; documented in ADR and AGENTS.md |
| SQLite lock contention | Short transactions, WAL, `busy_timeout`, no network I/O in transactions |
| Destination outage loses images | Persistent queue with backoff, max age, supersede |
| Single transient failure replaces live image | Fallback only after offline threshold |
| Fallback name mismatch | Names rendered from deterministic `slot_at` |
| Schema changes break updates | Alembic from day one, pre-migration backup, rollback |
| Inconsistent backup of WAL DB | SQLite online backup API inside the container |
| Lost/changed secret key | Clear error, rotation support, backup warning |
| SSH MITM | TOFU pinning by default, optional strict known_hosts |
| Partial remote files | Temp upload + rename, delete-then-rename fallback |
| SCP-only servers | Exec-channel mkdir/mv instead of SFTP |
| Notification flood/flapping | Transition-only, recovery threshold, mute |
| Night-time false alarms | Active hours per camera |
| Frozen camera image unnoticed | Optional stale detection via hash |
| Proxy breaks rate limit/IPs | `WCM_TRUSTED_PROXIES` |
| Disk exhaustion | Retention, quota, keep-local option, log rotation, disk warning |
| Large/decompression-bomb images | Streaming byte limit, Pillow pixel limit |
| Quality loss/CPU from re-encoding | JPEG passthrough |
| Stats slow or lost after retention | Hourly rollups |
| Slow start on large volumes | No recursive chown |
| DST filename collisions | Documented, `{utc}` placeholder |

## 18. Implementation phases (completed)

0. **Foundation revision** – [x] revised config/crypto/db/imaging, Alembic + `tzdata`,
   CI, ADRs. `ruff`, `pyright`, `pytest` and `alembic check` are green.
1. **Domain model** – [x] models, initial migration, settings store, storage,
   timeslots. `alembic check` reports no drift.
2. **Capture pipeline** – [x] fetch, validation, stale detection, camera state machine,
   scheduler, active hours, fetch concurrency limit.
3. **Transfer queue + protocols** – [x] queue, worker, batching, supersede,
   FTPS/SFTP/SCP, destination state machine, fallback rendering. Explicit FTPS is
   tested in-process with pyftpdlib; SFTP and SCP are tested against
   `docker-compose.test.yml`.
4. **Notifications** – [x] SMTP, Telegram, in-task retries, test endpoints.
5. **Web GUI + stats** – [x] auth, CSRF, rate limit, CRUD, link editor, thumbnails,
   dashboard, rollups, root-path support.
6. **Packaging** – [x] Dockerfile, compose, entrypoint, TLS modes, install script,
   tag-based update, rollback, backup and smoke test. Fresh install, update to a tag
   and rollback were exercised in a temporary checkout.
7. **Documentation + hardening** – [x] README, AGENTS.md, 20 ADRs, smoke test,
   retention/quota implementation. The 24 h load test with 20 cameras was not run.

## 19. Acceptance criteria

- Each camera auth type can be configured, tested and fetched.
- Each protocol/auth variant (FTPS explicit/implicit, SFTP/SCP with password/key)
  passes "test connection" and delivers files atomically.
- Several cameras in the same slot are uploaded to a destination over one connection.
- A destination outage of several hours delivers queued archive images afterwards and
  only the newest "latest" file.
- An offline camera results in the fallback image under the expected remote name(s);
  a single transient failure does not.
- Exactly one notification per outage and per recovery (cameras and destinations).
- Dashboard availability excludes manual tests and inactive hours.
- Credentials are unreadable in the SQLite file without `WCM_SECRET_KEY`.
- `install.sh` (install/update), `install.sh --rollback` and the deprecated
  `update.sh` wrapper work from a GitHub checkout.
- Data and queue survive container restarts; no duplicate or lost transfers.
- The app starts with a self-signed certificate by default.

## 20. Non-goals (0.1) and later candidates

Non-goals: multi-user/RBAC, video/RTSP recording, distributed workers, automatic
ACME certificates (use the proxy), archive bundles (zip/tar).

Later candidates: MJPEG first-frame extraction, cookie/form-login cameras, camera
client certificates (mTLS), WebDAV/HTTP PUT and S3 destinations, config
export/import, Prometheus `/metrics`, daily digest notifications, image overlays
(timestamp/watermark), resize per destination.

## 21. Review changelog (revision 2)

- Added persistent transfer queue with batching ("gebündelt") and supersede logic;
  previous plan uploaded immediately and lost images during destination outages.
- Per-camera/per-destination link object with custom remote paths, archive + latest.
- Filenames from deterministic wall-clock slots; added timezone support.
- Fallback only after offline threshold; modes `once`/`every_slot`; rendered on demand.
- Destination health monitoring and notifications (were missing).
- Active hours, mute, recovery threshold, stale detection.
- JPEG passthrough instead of always re-encoding.
- Cameras without destinations: local-only capture and preview, warning badges, and
  no automatic backfill when a destination is linked later (ADR 0021).
- TOFU host-key pinning as default instead of plain accept-new.
- SCP without SFTP dependency; FTPS TLS session reuse; delete-then-rename fallback.
- Alembic from day one; online SQLite backup; release tags; rollback.
- HKDF key separation, secret rotation, password hash option, trusted proxies,
  `WCM_ROOT_PATH`, TLS modes incl. `off` behind a proxy.
- Hourly stats rollups; quota and keep-local option.
- Multi-arch image, PUID/PGID, no recursive chown, python-based healthcheck.
- Tests per phase, real protocol tests via docker, pyright in CI.
- Draft foundation files marked as needing revision (phase 0).

## 22. Implementation status and deviations (0.1)

Verified: 95 tests plus 3 opt-in protocol tests, Ruff, Pyright, `alembic check`, Docker
build, healthy container, login/dashboard, SFTP/SCP/FTPS transfers, install, backup,
update and rollback scripts.

Deviations and deferred items:

- Implicit FTPS is implemented (custom TLS wrapper) but automated tests cover only
  explicit FTPS; implicit mode needs a manual verification against the target server.
- Fallback default in the form is `every_slot`; the plan's dynamic "once when a latest
  file exists" default is not implemented. Users can select `once` explicitly.
- Orphaned remote `.wcm-part` files are not proactively cleaned on the server; local
  `.part` files are cleaned. Atomic upload still prevents partial visible files.
- Notification delivery retries three times in-task; there is no persistent outbox.
- Stale-camera recovery clears the state silently; no recovery notification is emitted
  for a merely frozen image.
- Config export/import and archive bundles remain future work. Release tags publish a
  GitHub release from the notes and multi-arch images to GHCR; installations pull the
  release image by default and only build locally with `--build`.
- `git init` was not run in this workspace; `update.sh` needs a git checkout with an
  `origin` remote.
