# 0026 – Hardening after the security, stability and UX audit

- Status: accepted
- Date: 2026-12-03

## Context

A combined audit (security, stability, UI/UX) of 0.1.14 found, among smaller items:

- `install.sh --rollback` trusted files in `data/backups/`, which the container can
  write. A planted recovery point could run shell code on the host (GNU sed `e` flag)
  or write through symlinks during `tar` extraction.
- The daily cleanup held the SQLite writer lock longer than `busy_timeout`; captures and
  upload results then failed with "database is locked".
- Notifications were awaited inside capture jobs and inside the upload slot. A slow mail
  server made APScheduler skip capture slots silently.
- Archives skipped behind a failed older archive, and connection failures, consumed
  `max_attempts`; uploads could be given up after a few hours of outage.
- Stored credentials followed a changed camera address, destination server or SMTP
  host, so a stolen session could redirect them.
- Hourly/daily captures drifted by one hour across DST changes.
- Error pages were raw JSON, deletions without JavaScript were unconfirmed, and the
  camera flow did not lead to a first image.

## Decision

- Recovery points move to `recovery/` next to `.env` (host-owned, `0700`). Rollback
  validates commit, image and build flag, never passes values through `sed`, and
  extracts archives into a fresh directory. Legacy `data/backups/` points stay usable
  without restoring their `.env`.
- Cleanup deletes in committed chunks; `snapshots.captured_at` is indexed;
  `busy_timeout` is 30 s. Scheduler, worker and notification DB work runs in threads.
- Notifications are dispatched in the background. `Event.notify_attempts` drives a
  retry job (every 5 min, 24 h, 5 attempts); delivery failures are reported once.
- Only real upload attempts count against `max_attempts`; outages are bounded by
  `max_age_hours`, and giving up raises an `uploads_expired` event.
- Saving a camera, destination or SMTP setting with a changed endpoint requires the
  secret again (or removing it).
- Intervals of at least one hour that divide a day use a cron trigger in `WCM_TZ` and a
  local-day slot; shorter intervals keep the UTC rhythm.
- Additional limits: request body size (16 KiB for the public login), absolute session
  lifetime, login rate limit per IPv6 /64 plus a global cap, pixel limit checked before
  decoding, allowed image formats, plain template placeholders only, total camera fetch
  timeout, SCP command timeout.
- UI: HTML error pages, server-side delete confirmation, field-level error marking,
  first capture and preview after creating a camera, editable per-set overrides,
  readable event labels and filters.
- Supply chain: base image pinned by digest, GitHub Actions by commit SHA, runtime
  dependencies installed from a hash-locked `requirements.lock`; Dependabot proposes
  updates.

## Consequences

- Rollback no longer trusts anything the container can write.
- Long outages keep their queue until `max_age_hours`; operators get an event when
  uploads are given up.
- Existing daily schedules that were set in UTC terms now run at the same local time
  all year; the first run after the update follows the local wall clock.
- The dependency lock must be regenerated when `pyproject.toml` changes (see
  `AGENTS.md`).
