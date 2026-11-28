# 0003 – SQLite and single-instance deployment

- Status: accepted
- Date: 2026-11-28

## Context

Configuration, queue state, events and statistics must survive restarts. The expected
load is tens of cameras and snapshots every few seconds at most. Requiring PostgreSQL
or Redis would raise the installation barrier.

## Decision

Use SQLite with SQLAlchemy 2.0, WAL journaling, `foreign_keys=ON`, `busy_timeout=5000`
and `synchronous=NORMAL`. Run exactly one application container per database.
Schema changes use Alembic (`alembic upgrade head` on startup).

## Consequences

- No external database service; the database is one file under `data/`.
- Write transactions must be short. Network I/O (camera fetch, uploads, SMTP) never
  runs inside an open transaction.
- Multiple replicas would duplicate captures and contend for writes; scaling is
  vertical only.
- Backups must use the SQLite backup API, not a plain copy of a live WAL database.
- Alembic runs a pre-migration backup before applying pending revisions.

## Alternatives

- PostgreSQL: better concurrency, but adds an operational dependency.
- Plain files/JSON: no transactional queue or statistics.
- In-memory queue: loses images during restarts and destination outages.
