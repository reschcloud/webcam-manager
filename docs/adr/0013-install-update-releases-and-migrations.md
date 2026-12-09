# 0013 – Install, update, releases and migrations

- Status: superseded by 0032
- Date: 2026-11-28

## Context

Users should be able to install and update from GitHub without manual Docker work, and
a failed update must not destroy configuration or queue state.

## Decision

- `scripts/install.sh` is the single install and update entry point. Without an
  action flag it installs a directory without `.env` and updates a directory with
  `.env`; `--install`, `--update` and `--rollback` select a mode explicitly.
  It runs from a checkout or clones `WCM_REPO_URL` (`--repo-url`, `--dir`), and
  generates `.env` (random secret, random admin password, proposed timezone),
  certificates, builds, starts and waits for health.
- Update mode tracks release tags (`v*`) by default, supports `--ref`, requires a
  clean worktree (override with `--allow-dirty`), archives the complete `data/`
  directory and `.env`, checks out the target, pulls (or builds) the image and
  verifies health.
- `--rollback` restores the previous commit, database, payloads and `.env` from the
  latest update backup.
- After a successful update only the newest `WCM_KEEP_RECOVERY_POINTS` (default 3)
  recovery points are kept; rolled-back ones are removed. Release images of this
  repository that neither `.env` nor a remaining recovery point names are removed.
  Each recovery point holds all of `data/`, so unbounded growth would fill the disk.
- `scripts/update.sh` is a deprecated compatibility wrapper for
  `scripts/install.sh --update`.
- All operational scripts support `--help` and reject unknown options.
- Schema changes use Alembic from the first release; the container runs
  `alembic upgrade head` on startup. A pending migration triggers a consistent
  pre-migration backup in `data/backups/`.
- `scripts/backup.sh` provides manual database and `.env` backups; snapshots are
  optional because they can be large.

## Consequences

- "Update from GitHub" means checking out a tag, not pulling an arbitrary branch.
- Database backups are WAL-safe; plain file copies are not.
- Rollback also restores the schema-compatible database, so migrations are safe.
- A dirty worktree blocks updates to avoid losing local changes.
- Prebuilt images from GHCR are the default since ADR 0022; local builds are opt-in
  with `--build` for development and refs without a published image.

## Alternatives

- `git pull` on a branch: less reproducible; tags are the release boundary.
- Watchtower-style automatic updates: no health verification or rollback.
- Copying the SQLite file: unsafe with WAL and concurrent writers.
