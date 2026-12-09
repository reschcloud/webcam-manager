# AGENTS.md

Webcam Manager: a single-container FastAPI service that captures webcam stills on a
schedule, queues uploads to FTPS/SFTP/SCP servers, and exposes a server-rendered admin
GUI. Python 3.12, SQLite + Alembic, APScheduler, Jinja2. Decisions live in `adr/`;
the implementation plan is `PLAN.md`.

## Commands

```bash
# setup
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

# verify (run all four before finishing)
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pyright
.venv/bin/pytest

# local dev server (no TLS, no scheduler)
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret WCM_COOKIE_SECURE=false \
WCM_TLS_MODE=off WCM_SCHEDULER_ENABLED=false WCM_ALLOW_INSECURE_DEFAULTS=true \
.venv/bin/uvicorn app.main:app --reload --port 8000

# migrations
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic upgrade head
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic check

# docker (local build; production installs pull the GHCR image via install.sh)
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
./scripts/smoke-test.sh --build

# install / update / rollback (same script)
./scripts/install.sh
./scripts/install.sh --update
./scripts/install.sh --rollback

# release (clean tree, English notes file docs/release-notes/<version>.md)
./scripts/release.sh <major.minor.patch>
```

- Run a single test: `.venv/bin/pytest tests/test_pipeline.py::test_failure_marks_offline_and_queues_fallback -q`.
- The in-process explicit-FTPS test runs by default. External SFTP/SCP/FTPS tests are
  skipped unless `WCM_TEST_SFTP_PORT` / `WCM_TEST_SCP_PORT` / `WCM_TEST_FTPS_PORT` are
  set (see `docker-compose.test.yml`).

## Architecture

- `app/main.py` – app factory, auth middleware, security headers, lifespan
  (migrations, seed settings, workers, scheduler).
- `app/scheduler.py` – one capture job per enabled camera parameter set, camera state
  machine, cleanup.
- `app/transfers/queue.py` – persistent queue claim/backoff/supersede.
- `app/transfers/worker.py` – one worker per destination, batching, state/notifications.
- `app/transfers/protocols.py` – FTPS/SFTP/SCP clients, host-key policy, test upload.
- `app/transfers/messaging.py` – email/Telegram destinations (images sent as messages).
- `app/web/` + `app/templates/` – server-rendered GUI; `app/static/app.js` only.
- `app/migrations/` – Alembic; schema changes require a new revision.

## Invariants and gotchas

- **Exactly one Uvicorn worker.** APScheduler runs in-process; multiple workers would
  duplicate captures and uploads.
- **Startup fails closed** on default/short secrets or the default admin password;
  `WCM_ALLOW_INSECURE_DEFAULTS=true` is development-only. Sessions carry
  `WCM_SESSION_VERSION`; bump it to invalidate all sessions.
- **The dashboard is public** (`/` and `/cameras/<id>/latest.jpg`, `PUBLIC_PATHS` in
  `app/main.py`). Without a session it must not show issue details, events, disk space
  or admin links (`{% if user %}` in `dashboard.html`). Sign-in is password only; there
  is no user name (ADR 0029).
- **Update check** (`app/updatecheck.py`, ADR 0030): in-memory only, link built from the
  version, admin-only footer note; `WCM_UPDATE_CHECK=false` in tests.
- **Never log request URLs or tokens.** `app/logging_utils.py` redacts query values and
  Telegram bot tokens; keep `httpx`/`httpcore` at WARNING.
- **Camera redirects are same-origin only** and cannot downgrade HTTPS→HTTP.
- **SSH host keys are strict by default**: entries in `WCM_KNOWN_HOSTS` are enforced,
  unknown hosts are pinned on first use (TOFU), and later key changes are rejected.
- **No network I/O inside a DB transaction.** Load detached runtime/config data, close
  the session, fetch/upload, then record results in a short transaction. Never `await`
  between a `flush()` and the `commit()` of a write (read uploads first).
- **Synchronous DB work stays off the event loop** in scheduler, worker and notify
  code: put it in a sync function and call it via `asyncio.to_thread`. Cleanup deletes in
  committed chunks so the writer lock is held only briefly.
- **Notifications never block captures or uploads.** Use `notify.dispatch(event_ids)`;
  failed deliveries are retried every 5 min for 24 h (`Event.notify_attempts`).
- **A camera has up to three parameter sets** (`CameraVariant`). Protocol and IP/domain
  belong to the camera; each set adds only its path/parameters, schedule and filenames.
  Legacy camera fields mirror the first enabled set. An empty variant list uses the
  legacy camera fields as one implicit set. Only the first enabled set updates the
  GUI preview (`data/preview/<camera>.jpg`), matching what "Capture now" captures.
- **Placeholder images**: camera image (`data/fallback/<id>.jpg`) → global image
  (`data/fallback/default.jpg`, Settings) → generated. Cleanup must keep `default.jpg`.
- **Filenames come from `slot_at`, not fetch completion.** Fallback images must use the
  same rendered remote names as the missing capture. `{variant}`/`{variant_slug}` are
  available in templates.
- **Email/Telegram destinations** reuse the notification SMTP server and bot; they
  store only `recipients` (empty = notification recipients) and never keep file-server
  credentials. The newest image of each set is `data/preview/<camera>-set<set>.jpg`
  (set 0 = camera without sets); the worker sends that file. Each link sends one set:
  `CameraDestination.message_variant_id`, or the first enabled set (`queue.message_set`). "Right after capture"
  queues one `message` transfer per capture (`remote_path` = `camera-<id>`, no
  fallback). Interval/schedule destinations queue nothing at capture time:
  `queue.start_message_run` runs at each run time and queues the newest capture
  (`message_image="latest"`, never the same capture twice) or sets
  `message_wait_since` so the first capture after it is queued (`"next"`). See ADR 0028.
- **Local file names are fixed** (`timeslots.LOCAL_TEMPLATE`, with `{variant_slug}/`
  for a parameter set). There is no user setting for them.
- **`latest` transfers are superseded** by newer ones for the same remote path, already
  when the newer one is enqueued (pending only, never `in_progress`) and again at claim.
  Archive transfers are delivered in order. One connection per destination per batch.
- **Local files are kept** while a transfer is pending and when a transfer is
  `failed`/`expired` (manual retry), not only when `keep_local_after_upload` is set.
  Payloads are unlinked only after terminal transfer state is committed.
- **Payload paths are collision-safe.** The rendered template is used normally, but a
  short suffix is added when an existing file would be overwritten.
- **`age_anchor` is the expiry clock; `created_at` is the FIFO order.** Manual retries
  reset the former only. `claimed_at` recovers stranded `in_progress` rows.
- **`max_attempts` counts real upload attempts only.** Connection failures and archives
  skipped behind a failed older archive refund their attempt (`queue.defer_transfer`);
  only `max_age_hours` gives up on them.
- **Update takes a full `data/` archive** after stopping the container; rollback
  restores DB, payloads and `.env`. Do not replace this with an online DB-only copy.
  Recovery points live in `recovery/` next to `.env`, never in the container-writable
  `data/`; rollback validates every value it reads and extracts into a fresh directory.
- **Interval- and schedule-mode destinations** (`upload_schedule`, cron in `WCM_TZ`)
  are normally timer-driven and keep a due time, so a wake-up does not move the next
  run; a newly created worker
  gets one immediate wake-up. Use `wake_destinations(..., force=True)` for explicit
  retries.
- **Secrets** are Fernet-encrypted with an HKDF key from `WCM_SECRET_KEY`. Changing the
  key without `WCM_SECRET_KEY_PREVIOUS` makes stored credentials unreadable. Never render
  stored secrets in forms; blank input means "keep". A stored secret never follows a
  changed camera address, destination server or SMTP host: require re-entry.
- **SQLite** is single-writer. Keep transactions short; use the backup API, never a file
  copy of a live WAL DB.
- **Alembic is mandatory** for schema changes. Do not use `create_all` in app code.
  Run `alembic check`; CI fails on drift.
- **Template paths** must stay inside the snapshot root (local) or destination base
  directory (remote). Use the helpers in `app/timeslots.py`/`app/util.py`.
- **Icons are MDI only** (`app/web/icons.py`, Jinja globals `mdi()` and
  `destination_icon()`). Add new icons there from `@mdi/js`; no other icon sets.
- **CSP blocks inline scripts.** Put JS in `app/static/app.js` (or `theme.js`), not in
  templates. The UI follows the microvms-acap calm tokens: one 15px font size,
  borderless surfaces, blue accent, status dots; theme is Auto/Light/Dark via
  `theme.js` before first paint.
- **Tests set `WCM_*` env in `tests/conftest.py` before importing app modules** because
  `app/db.py` builds the engine at import time.
- **Container runs as UID/GID 1000** (entrypoint `setpriv`); `data/` and `certs/` are
  chowned at startup. Changing `WCM_PUID`/`WCM_PGID` is supported by the entrypoint.
- **Times**: DB and scheduler use naive UTC; filenames/active hours use `WCM_TZ`.
  Hourly-or-longer intervals that divide a day follow the local wall clock (cron
  trigger in `WCM_TZ`, `slot_for(..., zone)`); shorter ones keep a UTC rhythm.
- **Destructive POSTs need `confirmed=1`** (`confirmation_page` in `app/web/common.py`);
  `app.js` sets it after the JS dialog, without JS the server asks.
- **Runtime dependencies are locked** in `requirements.lock` (hashes, two-week cooldown).
  After changing dependencies in `pyproject.toml`, regenerate it with
  `uv pip compile pyproject.toml --universal --python-version 3.12 --generate-hashes
  --exclude-newer <date two weeks ago> --no-header -o requirements.lock`.
- **Long-running growth is bounded**: retention cleanup (daily 03:15) also expires
  backlog of disabled destinations and removes preview/fallback leftovers; updates keep
  `WCM_KEEP_RECOVERY_POINTS` recovery points and prune unused release images.
- **ADRs** are the place for cross-cutting decisions; update the relevant ADR or add a
  new one instead of only changing code.
