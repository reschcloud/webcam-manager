# 0032 – Install and update with setup.sh

- Status: accepted (admin password changed by ADR 0037)
- Date: 2026-12-09

## Context

Up to 0.6 an installation was a git checkout: `scripts/install.sh` checked out a release
tag, pinned `WCM_IMAGE` and could also build locally; `--update` and `--rollback` used
recovery points in `recovery/`. The project standard (ADR 0031) defines one `setup.sh`
contract for all apps: an installation folder holds only `compose.yaml`, `.env`,
`.env.example`, `setup.sh`, the data folders and `backups/`, and the version is pinned in
`.env`.

## Decision

- **`setup.sh`** is the template script; only its configuration block is app-specific
  (`APP_SLUG=webcam-manager`, `PREFIX=WCM`, `DEFAULT_PORT=8443`, `DATA_DIRS=data`,
  `KEEP_BACKUPS=3`). Commands: `install`, `update [X.Y.Z]`, `rollback`, `status`,
  `backup`. Install: `curl -fsSL …/main/setup.sh | sh`.
- **`compose.yaml`** uses `ghcr.io/reschcloud/webcam-manager:${WCM_VERSION}`; there is no
  `latest` and no build section. Missing `WCM_VERSION` stops compose with a message that
  points to the migration script.
- **Everything persistent is under `data/`**, including the certificates
  (`data/certs/`). The container mounts only `./data:/data`.
- **Port and TLS:** the app listens on 8000 in the container; `WCM_BIND`/`WCM_PORT`
  (default `0.0.0.0:8443`) publish it. TLS stays on by default (`WCM_TLS=self-signed`),
  because the GUI holds camera and server credentials and is often reached directly in
  the LAN. This deviates from the template default (HTTP on 127.0.0.1 behind a proxy);
  `WCM_TLS=off` with `WCM_BIND=127.0.0.1` is the reverse-proxy setup.
- **Admin password:** on install `setup.sh` generates a random password, hashes it with
  the release image (`python -m app.cli hash-password --stdin`, no network), stores only
  `WCM_ADMIN_PASSWORD_HASH` in `.env` and shows the password once.
- **Backups** are full `tar` archives of `data/`, `.env` and `compose.yaml`, made with the
  container stopped (as before: never an online copy of the WAL database). `rollback`
  restores the newest archive, version included.
- **Migration:** `scripts/migrate-to-setup.sh` moves a 0.6 checkout once, in place:
  pull the image first, write the new `.env` (renamed keys, `WCM_VERSION`, password
  hash), stop the old container, archive, move `data/` and `certs/`, swap the folders
  (the checkout stays as `<folder>.git-checkout`), start and wait for healthy. On any
  failure it puts everything back and starts the old container again.
  `scripts/install.sh` remains only as a stub that prints the new commands.

## Consequences

- Installations no longer need git, and updates no longer touch source files.
- Local builds are for development only (`compose.dev.yaml`, version `dev`).
- Recovery points in `recovery/` from 0.6 stay in the old checkout; new backups are in
  `backups/`.
- Supersedes ADR 0013 and ADR 0022.

## Alternatives considered

- **Keep `install.sh` next to `setup.sh`:** two install paths to test and document.
- **Plain HTTP by default as in the template:** would send credentials in clear text in
  the common LAN setup.
- **Ask for the admin password during install:** fails with `curl | sh` without a
  terminal; a generated password that is shown once works everywhere.
