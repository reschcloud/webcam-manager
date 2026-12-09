# 0012 – Local cache, retention and statistics rollups

- Status: accepted
- Date: 2026-11-28

## Context

Snapshots can accumulate quickly. Statistics must remain available for long periods
without keeping every raw snapshot row, and files referenced by pending uploads must
not be deleted.

## Decision

- Snapshots live under `data/snapshots` using the per-camera local template; writes are
  atomic (`.part` + `os.replace`).
- Only one local file per snapshot; transfers reference the snapshot row and read the
  file. A file is deleted only when no `pending`/`in_progress` transfer references it
  and `keep_local_after_upload` is false.
- Retention: snapshot files/raw rows 30 days, events 90 days, hourly stats 400 days
  (configurable, `0` disables). Optional total cache quota evicts the oldest
  unreferenced snapshots.
- Orphaned files older than one day and stale `.part` files older than one hour are
  removed by the daily cleanup job, in `data/preview/` and `data/fallback/` as well
  (including images of deleted cameras).
- Queued uploads of a disabled destination expire after its `max_age_hours`; workers
  only run for enabled destinations, so they would otherwise pin their snapshots.
- After cleanup the WAL is checkpointed and truncated (`journal_size_limit` 64 MB).
- Aggregate camera and destination statistics per hour in separate tables,
  upserted in the same short transaction as the raw snapshot/transfer result. The
  dashboard reads rollups only.
- Every capture of the first enabled parameter set overwrites `data/preview/<camera_id>.jpg`. The GUI
  (dashboard, camera list, camera page) always shows the newest successful capture
  from this copy, so previews stay current even when the payload is deleted after
  upload. The copy is removed with the camera.

## Consequences

- Long-term availability charts survive raw-row cleanup and stay fast.
- The cleanup job must respect the queue to avoid deleting files that are still needed.
- Manual test captures are stored but excluded from statistics.
- Choosing a short quota can remove evidence of an outage; the default is unlimited.

## Alternatives

- Keep all snapshots forever: disk exhaustion.
- Compute dashboard stats from raw rows: slower and loses history after retention.
- Store images in SQLite: bloats backups and the database.
