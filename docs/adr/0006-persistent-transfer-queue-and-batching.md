# 0006 – Persistent transfer queue and batched uploads

- Status: accepted (runs and archive order changed by ADR 0042)
- Date: 2026-11-28

## Context

Uploads must survive destination outages and container restarts. "Bundled" upload was
interpreted as delivering all pending files over one connection per destination per
run, not as creating zip/tar archives. Several cameras often capture in the same slot,
so per-file connections would be wasteful.

## Decision

Persist one `Transfer` row per snapshot, destination and kind (`archive`, `latest`,
`fallback_archive`, `fallback_latest`). A per-destination worker:

- wakes on enqueue (immediate mode, 3 s debounce), on its interval, or at the next
  time of its cron schedule (`upload_schedule`, five fields, `WCM_TZ`; waits are capped
  at one hour so a changed schedule or clock is picked up, and a run time that has been
  processed is never scheduled again),
- claims a due batch, oldest first with archive before latest,
- opens one connection and uploads the batch,
- records results and destination health in a short transaction.

Retries back off 30 s, 2 min, 10 min, 30 min, then hourly. Transfers become `failed`
after `max_attempts` and `expired` after `max_age_hours`. For a fixed remote filename,
older pending `latest` items are marked `superseded` so only the newest version is
delivered after an outage. `in_progress` rows are reset to `pending` on startup.

## Consequences

- Images are not lost when a destination is temporarily unavailable.
- One connection per destination per run; no parallel connections to the same server.
- Queue state is visible in the GUI and can be retried.
- The queue must be monitored (backlog, oldest item, expired transfers).

## Alternatives

- Immediate per-file upload: simpler, but loses images during outages and opens many
  connections.
- Archive bundles (zip/tar): complicates consumers and partial failure handling, and
  was not required.
