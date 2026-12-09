# 0004 – In-process scheduler with a single worker

- Status: accepted
- Date: 2026-11-28

## Context

Captures must run on wall-clock aligned intervals. A separate scheduler process or an
external cron would add deployment complexity and another failure mode.

## Decision

Use APScheduler 3.x `AsyncIOScheduler` inside the FastAPI process. Create one interval
job per enabled camera with `max_instances=1`, `coalesce=True` and a misfire grace
time of half the interval. Rebuild jobs from the database on startup. Ownership
changes (create, edit, enable, delete) reschedule immediately.

The container must run exactly one Uvicorn worker. This is documented in README,
PLAN and AGENTS.md.

## Consequences

- No Redis, broker or separate scheduler container.
- Missed runs during downtime are not replayed; the next aligned slot runs.
- A long capture cannot overlap itself; later runs coalesce.
- Horizontal scaling would require an external scheduler and is out of scope.

## Alternatives

- System cron: no access to app state, harder to configure inside Docker.
- Celery/Redis: heavy for this workload.
- APScheduler with a persistent job store: still not multi-worker safe and adds state
  duplication; jobs are cheap to rebuild.
