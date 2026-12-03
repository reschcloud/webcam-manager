# 0011 – Time slots, timezones and filename templates

- Status: accepted
- Date: 2026-11-28

## Context

Filenames should be predictable and human-readable. If they were based on the actual
fetch time, a delayed or missed capture would not have a deterministic expected name,
and fallback uploads could not replace the correct file. Users also think in local
time, while scheduling and database timestamps should be stable.

## Decision

- Compute a wall-clock aligned `slot_at` in UTC:
  `floor((epoch - offset) / interval) * interval + offset`.
- Render **all** filenames (local and remote) from `slot_at`, not from fetch completion.
- Store timestamps as naive UTC. Render templates and active hours in `WCM_TZ`.
- Optional `random_offset_seconds` adds a random delay after the slot before fetching.
  It does not change `slot_at`, filenames or duplicate detection; it only spreads
  requests when many cameras share a server.
- Template context: `{camera}`, `{camera_slug}`, `{variant}`, `{variant_slug}`,
  `{destination}`, `{destination_slug}`, `{timestamp}` (aware local datetime, supports
  format specs), `{utc}`, `{date}`, `{time}`, `{ext}`.
- Unknown placeholders are validation errors when saving. Local paths must remain
  inside the snapshot root; remote paths must remain below the destination base
  directory and render a plain filename.

## Consequences

- A missed slot has the same expected remote name as the real capture, so fallback
  uploads fill the gap.
- Delayed fetches keep the scheduled slot name instead of drifting.
- Random offsets avoid synchronized camera bursts without making filenames random.
- DST transitions can make two local wall-clock times map to different UTC slots; the
  default template is documented and `{utc:...}` is available for collision-free names.
- Users must set `WCM_TZ` correctly if they expect local filenames; install.sh proposes
  the host timezone.

## Alternatives

- Fetch-time filenames: unpredictable and incompatible with fallback replacement.
- UTC-only UI: simpler but confusing for operators.
- Store timezone-aware timestamps in SQLite: SQLite has no timezone type and mixing
  aware/naive values causes subtle bugs.
