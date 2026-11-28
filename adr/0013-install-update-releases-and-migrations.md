# 0013 – Install, update, releases and migrations

- Status: accepted
- Date: 2026-11-28

## Context

Users should be able to install and update from GitHub without manual Docker work, and
a failed update must not destroy configuration or queue state.

## Decision

- `scripts/install.sh` runs from a checkout or clones `WCM_REPO_URL`; it generates
  `.env` (random secret, random admin password, proposed timezone), certificates,
  builds, starts and waits for health.
- `scripts/update.sh` tracks release tags (`v*`) by default, supports `--ref`,
  requires a clean worktree (override with `--allow-dirty`), backs up the database
  with the SQLite online backup API and the `.env`, checks out the target, rebuilds
  and verifies health.
- `scripts/update.sh --rollback` restores the previous commit, database and `.env`
  from the latest update backup.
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
- Prebuilt images/GHCR are intentionally not required.

## Alternatives

- `git pull` on a branch: less reproducible; tags are the release boundary.
- Watchtower-style automatic updates: no health verification or rollback.
- Copying the SQLite file: unsafe with WAL and concurrent writers.
