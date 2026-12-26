# AGENTS.md

Instructions for coding agents working on Webcam Manager. This file is the single source
of truth; `CLAUDE.md` only points here. Keep it current: when a command, an invariant or a
convention changes, change it here in the same commit.

Follows the reschcloud project standard 1.0
(<https://github.com/reschcloud/project-template/blob/main/STANDARD.md>).

## Overview

Webcam Manager is a single-container service for people who run webcams: it captures
stills on a schedule, keeps local copies and sends them to FTPS/SFTP/SCP servers, email
or Telegram, with a server-rendered admin GUI in German and English.

Stack: Python 3.12 or newer (the image has 3.15, ADR 0044), FastAPI, Jinja2, SQLite + SQLAlchemy + Alembic, APScheduler; one
Docker image from GHCR, installed and updated with `setup.sh`. Functional specification:
`docs/spec.md`; open ideas: `docs/backlog.md`.

## Commands

```sh
# setup
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

# verify: run all of these before finishing a change
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pyright
.venv/bin/pytest
.venv/bin/reuse lint
.venv/bin/shellcheck -S warning setup.sh scripts/*.sh

# run locally (HTTP, no scheduler, no update check)
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret WCM_COOKIE_SECURE=false \
WCM_TLS=off WCM_SCHEDULER_ENABLED=false WCM_UPDATE_CHECK=false \
WCM_ALLOW_INSECURE_DEFAULTS=true .venv/bin/uvicorn app.main:app --reload --port 8000

# migrations
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic upgrade head
WCM_DATA_DIR=./data WCM_SECRET_KEY=dev-secret .venv/bin/alembic check

# container: local build (version "dev"; .env needs a WCM_VERSION value) and smoke test
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
./scripts/smoke-test.sh --build

# third-party licence list of the Python packages (after dependency changes)
.venv/bin/python scripts/third_party_licenses.py

# release (see "Release")
./scripts/release.sh X.Y.Z

# GitHub settings: Dependabot alerts and security updates must be on (--check to verify)
./scripts/github-settings.sh
```

## Architecture

- `app/main.py` – app factory, auth middleware, security headers, lifespan
  (migrations, seed settings, workers, scheduler).
- `app/scheduler.py` – one capture job per enabled camera parameter set, cleanup, checks.
- `app/capture.py` – one capture: fetch, save, queue the transfers, camera state machine.
- `app/transfers/queue.py` – persistent queue claim/backoff/supersede.
- `app/transfers/worker.py` – one worker per destination: loop, runs, batches.
- `app/transfers/records.py` – database and file side of a batch: claim, payloads, results,
  destination state.
- `app/transfers/protocols.py` – FTPS/SFTP/SCP clients, host-key policy, test upload.
- `app/transfers/messaging.py` – email/Telegram destinations (images sent as messages).
- `app/web/` + `app/templates/` – server-rendered GUI (the camera form is read and checked in
  `camera_form.py`); `app/static/app.js` only.
- `app/passkeys.py` – sign-in with passkeys (WebAuthn, ADR 0046).
- `app/i18n.py` + `app/locales/de.json` – GUI languages; `app/eventtext.py` – events in
  the viewer's language.
- `app/updatecheck.py` – daily release check (ADR 0033).
- `setup.sh` – install/update/rollback/backup of an installation folder (ADR 0032);
  `scripts/migrate-to-setup.sh` – one-time move of a 0.6 git checkout.
- `app/migrations/` – Alembic; schema changes require a new revision.

## Invariants and pitfalls

- **Exactly one Uvicorn worker.** APScheduler runs in-process; multiple workers would
  duplicate captures and uploads.
- **Startup fails closed** on default/short secrets or the default admin password;
  `WCM_ALLOW_INSECURE_DEFAULTS=true` is development-only. Sessions carry
  `WCM_SESSION_VERSION` and a fingerprint of the password; changing either invalidates
  all sessions. "Stay signed in" adds a signed `wcm_remember` cookie that restores the
  session until `WCM_REMEMBER_MAX_AGE` (ADR 0039).
- **The GUI login is only `WCM_ADMIN_PASSWORD` in `.env`, in plain text** (ADR 0037, 0045).
  The sign-in form has no user name field, not even a hidden one, and the password input has
  an `id` and a separate `<label for>`: this is the markup of pishow, where Strongbox on iOS
  offers AutoFill.
  `WCM_ADMIN_PASSWORD_HASH` is a legacy fallback for 0.7 installations, used only while
  the plain text is empty; do not document or extend it.
- **Passkeys** (`app/passkeys.py`, ADR 0046) are additional; the password always works. The
  domain comes from the `Origin` header, challenges live in memory (one worker). A new passkey
  needs the password again; all attempts share the sign-in limit. A session started with a
  passkey and its `wcm_remember` cookie store the credential ID and end when the passkey is
  deleted. The JSON routes under `/login/passkey` are public (`LOGIN_PATHS` in `app/main.py`).
- **The dashboard is public** (`/` and `/cameras/<id>/latest.jpg`, `PUBLIC_PATHS` in
  `app/main.py`). Without a session it must not show issue details, events, disk space
  or admin links (`{% if user %}` in `dashboard.html`). Sign-in checks
  `WCM_ADMIN_PASSWORD` or a passkey.
- **Update check** (`app/updatecheck.py`, ADR 0033): at most one request a day, never in
  a `dev` build, link built from the version, hint and version admin-only (the dashboard
  is public); `WCM_UPDATE_CHECK=false` in tests.
- **Every GUI text goes through `t()`** (templates, Python) or `N_()` (module constants,
  translated where shown); JS texts are listed in `i18n.JS_MESSAGES`. The English text is
  the id; add the German text to `app/locales/de.json`. Placeholders are named
  (`{name}`); never pass English fragments into a message. Events store
  `event_text(N_(...), **params)`. Notifications, logs and placeholder images stay
  English (ADR 0034).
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
  failed deliveries are retried every 5 min for 24 h (`Event.notify_attempts`), only for
  the recipients that did not get the message (`Event.notify_done`).
- **One outage, one event**: a failure while `Camera.recovering` is the same outage, and the
  recovery waits until no other active set fails (ADR 0043). Unchanged images are counted
  per set (`CameraVariant.identical_count`).
- **Telegram notifications use the standard format**: bold `Webcam Manager`, blank line,
  status emoji + message, blank line, timestamp. Emojis follow the event tone in
  `notify.EVENT_STATUS` (`❌` error, `⚠️` warn, `✅` ok, `ℹ️` info/test). See the
  reschcloud project standard section 12 (`snippets/telegram/`).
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
  Archive transfers of one parameter set are delivered in order; a failed archive never
  blocks other cameras or sets (ADR 0042). One connection per destination per batch.
- **A run is completed.** The worker sends batches until nothing is due and retries failed
  transfers of the run at their backoff time, also for interval/schedule destinations
  (`TransferWorker._created_until`, `_run_paths`). Newer archives wait for the next run.
- **Expired images make at most one event per outage and day** (`records._note_expired`);
  permanent errors of the server count as a failure of the destination.
- **SSH calls that wait for a channel answer need `protocols._deadline`**; paramiko has no
  timeout there.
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
- **Everything persistent is under `data/`** (certificates in `data/certs/`); the
  container mounts only `./data:/data` and listens on 8000. `setup.sh update` takes a
  full archive of `data/`, `.env` and `compose.yaml` with the container stopped; do not
  replace this with an online DB-only copy. `compose.yaml` pins
  `${WCM_VERSION}`; never `latest`.
- **Interval- and schedule-mode destinations** (`upload_schedule`, cron in `WCM_TZ`)
  are normally timer-driven and keep a due time, so a wake-up does not move the next
  run; a newly created worker
  gets one immediate wake-up. Use `wake_destinations(..., force=True)` for explicit
  retries.
- **Secrets** are Fernet-encrypted with an HKDF key from `WCM_SECRET_KEY`. Changing the
  key without `WCM_SECRET_KEY_PREVIOUS` makes stored credentials unreadable. Never render
  stored secrets in forms; blank input means "keep". A stored secret never follows a
  changed camera address, destination server or SMTP host: require re-entry. This includes
  secrets that the selected authentication type does not use, and inactive sets.
- **SQLite** is single-writer. Keep transactions short; use the backup API, never a file
  copy of a live WAL DB.
- **Alembic is mandatory** for schema changes. Do not use `create_all` in app code.
  Run `alembic check`; CI fails on drift. All pending revisions run in one transaction
  (`migrations/env.py`): do not commit or switch pragmas inside a revision.
- **Template paths** must stay inside the snapshot root (local) or destination base
  directory (remote). Use the helpers in `app/timeslots.py`/`app/util.py`.
- **Icons are MDI only** (`app/web/icons.py`, Jinja globals `mdi()` and
  `destination_icon()`). Add new icons there from `@mdi/js`; no other icon sets.
- **CSP blocks inline scripts.** Put JS in `app/static/app.js` (or `theme.js`), not in
  templates. The UI follows DESIGN.md (ADR 0035, details in ADR 0015): one 15px font
  size, borderless surfaces, blue accent, status dots; theme Auto/Light/Dark via
  `theme.js` before first paint; hover rules only inside `@media (hover: hover)`.
- **Tests set `WCM_*` env in `tests/conftest.py` before importing app modules** because
  `app/db.py` builds the engine at import time.
- **Container runs as UID/GID 1000** (entrypoint `setpriv`); `data/` is
  chowned at startup. Changing `WCM_PUID`/`WCM_PGID` is supported by the entrypoint.
- **Times**: DB and scheduler use naive UTC; filenames/active hours use `WCM_TZ`.
  Hourly-or-longer intervals that divide a day follow the local wall clock (cron
  trigger in `WCM_TZ`, `slot_for(..., zone)`); shorter ones keep a UTC rhythm.
- **Destructive POSTs need `confirmed=1`** (`confirmation_page` in `app/web/common.py`);
  `app.js` sets it after the JS dialog, without JS the server asks.
- **The Python version of the image** is the same in `Dockerfile` and in the `image` entry of
  the matrix in `ci.yml`; a new minor version is a deliberate change of both (ADR 0044).
- **Runtime dependencies are locked** in `requirements.lock` (hashes, two-week cooldown).
  After changing dependencies in `pyproject.toml`, regenerate it with
  `uv pip compile pyproject.toml --universal --python-version 3.12 --generate-hashes
  --exclude-newer <date two weeks ago> --no-header -o requirements.lock`.
- **Long-running growth is bounded**: retention cleanup (daily 03:15) also expires
  backlog of disabled destinations and removes preview/fallback leftovers; `setup.sh`
  keeps three automatic backups.

## Tests

- `pytest` covers the queue, workers, protocols (in-process explicit FTPS; real SFTP/SCP/
  FTPS servers only with `WCM_TEST_*_PORT`, see `compose.test.yaml`), scheduler, web
  routes and security hardening, migrations, the update check and passkeys (with a software
  authenticator; real devices and AutoFill are not tested).
- Run a single test: `.venv/bin/pytest tests/test_pipeline.py::test_failure_marks_offline_and_queues_fallback -q`.
- `tests/test_i18n.py` fails on GUI texts without a German entry, unused entries,
  different placeholders and untranslated text in templates.
- `tests/test_setup_sh.py` runs `setup.sh` (update, failed update, backup, rollback) in a
  temporary folder with stubs for `docker`, `curl` and `sudo`.
- Not tested automatically: the installation with `setup.sh`, `scripts/migrate-to-setup.sh`
  (test them by hand with the same stubs when changing them), the real container
  (`./scripts/smoke-test.sh --build`).

## Release

- Write `docs/release-notes/vX.Y.Z.md` first (English, user's point of view, section
  `## Upgrade notes`, "None." if there are none), then run `./scripts/release.sh X.Y.Z`.
- The tag starts `.github/workflows/release.yml`; it publishes the image first and the
  GitHub release after it, because the update check and `setup.sh` trust
  `releases/latest`. It fails if tag, `app/__init__.py` and notes do not agree.
- Changes to `compose.yaml`, `.env.example` or `setup.sh` that need action from operators
  go into the upgrade notes.

## Architecture decisions

ADRs live in [`docs/adr/`](docs/adr/README.md), template `docs/adr/template.md`.

- Write an ADR when there were real alternatives or the reason is not obvious from the
  code. Add it to the index in the same commit.
- Accepted ADRs are not rewritten. A changed decision gets a new ADR; the old one gets
  `Status: superseded by NNNN`.
- Read the ADRs that touch an area before changing it.

## Conventions

- Language: code, comments, commit messages, this file, ADRs, README and release notes in
  English; GUI in German and English (`app/locales/de.json` in sync).
<!-- REUSE-IgnoreStart -->
- Every new source file starts with
  `SPDX-FileCopyrightText: 2026 Michael Resch` and
  `SPDX-License-Identifier: EUPL-1.2`. Documentation (`*.md`), templates and files
  without comment syntax are covered by `REUSE.toml`.
<!-- REUSE-IgnoreEnd -->
- New shipped third-party code goes into `THIRD_PARTY_NOTICES.md` with version, license
  and location of the license text.
- The browser loads nothing from third parties; the server fetches only what it needs and
  sends nothing that identifies the installation.
- Never commit `.env` or other secrets, files from `data/` or `backups/`, or real
  personal data; use made-up example data.
- Do not change behavior described in an accepted ADR without writing a new ADR.
