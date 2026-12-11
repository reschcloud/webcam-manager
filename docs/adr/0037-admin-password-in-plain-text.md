# 0037 – The GUI password is a plain-text value in .env

- Status: accepted
- Date: 2026-12-11

## Context

Up to 0.7 the GUI password could be set two ways: `WCM_ADMIN_PASSWORD` in plain text or
`WCM_ADMIN_PASSWORD_HASH` as a scrypt hash, and the hash won when both were set
(ADR 0009). `setup.sh` generated a password, hashed it with the release image, showed it
once and kept only the hash (ADR 0032). In practice this caused trouble:

- `.env` often held both keys. Changing the plain text then did nothing, without a hint.
- A forgotten password could not be read back; a new one needed a `docker compose exec`
  command and quoting the hash correctly in `.env`.
- `setup.sh` needed the release image only to make the hash.

The hash protects little: `.env` is mode `0600` and already holds `WCM_SECRET_KEY`, which
decrypts every stored camera and server credential and signs the sessions. Anyone who can
read `.env` controls the installation with or without the password. Filmlog, the sibling
project under the same standard, uses one plain-text key (its ADR-0036).

## Decision

- The GUI password is `WCM_ADMIN_PASSWORD` in `.env`, in plain text, at least
  12 characters, read at each start. The startup check fails closed when it is empty,
  `admin` or shorter.
- `WCM_ADMIN_PASSWORD_HASH` is no longer documented or created. It is still accepted
  while `WCM_ADMIN_PASSWORD` is empty, so 0.7 installations keep working; the app logs a
  warning then. A hash next to a plain-text password is ignored and logged as such.
- Each session stores a keyed fingerprint (HMAC with a key derived from
  `WCM_SECRET_KEY`) of the active password. A changed password ends all sessions at
  their next request.
- `setup.sh install` asks for a password or generates one and writes it to `.env`.
  `setup.sh update` removes a hash that is next to a plain-text password and warns when
  only a hash is left. `python -m app.cli hash-password` only points to `.env`.

## Consequences

- One place to look and change; the operator can read the password back from `.env`.
- The password is stored in plain text on the server. Backups of `.env` contain it,
  as they already contain `WCM_SECRET_KEY`.
- The legacy hash path stays until a later release removes it; that removal needs an
  upgrade note for installations that still have only the hash.

## Alternatives considered

- **Only the hash** – safer at rest, but every change needs the CLI and correct quoting,
  and a lost password cannot be recovered; the gain is small next to `WCM_SECRET_KEY`.
- **Keep both** – the cause of the confusion.
- **Password in the database, changed in the GUI** – needs a reset path when it is lost
  and differs from the sibling project.
