# 0025 – Camera parameter sets

- Status: accepted
- Date: 2026-12-03
- Changed by: [0028](0028-message-destinations-send-at-run-time.md) (fixed local file names)

## Context

A camera often provides more than one useful still-image variant: a small preview and a
large snapshot, or different resolutions for dashboards and archives. The original
model stored exactly one URL and one schedule per camera. Users had to create multiple
cameras for the same device, duplicating credentials and destination links.

## Decision

- A camera owns up to **three parameter sets** (`CameraVariant`). Protocol and IP/domain
  are configured once on the camera; a set holds only its path/parameters, interval,
  offset, random spread, active hours and optional
  archive/latest filename overrides. The stored variant URL is composed from the camera
  origin and the set path.
- Authentication, timeout, request headers and destination links stay camera-level.
- Each enabled set gets its own APScheduler job. The job id is
  `camera-<id>-v<variant-id>`; the legacy `camera-<id>` job remains for cameras without
  variants.
- Snapshots store `variant_id` (nullable). Events include the set name when a variant is
  involved. The dashboard/list keep camera-level aggregates and the newest snapshot.
- Destination templates gain `{variant}` and `{variant_slug}`. A set may override the
  destination's archive and latest filename patterns; blank overrides fall back to the
  destination patterns.
- The legacy camera URL/schedule/local-template columns mirror the first enabled set so
  older code, tests and backups keep working. A camera without variants is treated as
  one implicit set.
- The GUI calls them "Parameter Sets". Since 0.5.1 the form has no fixed offset;
  saving a set stores offset 0. The random delay sits next to the interval.
- Validation rejects saving without at least one enabled set, duplicate set names,
  invalid URLs/userinfo and per-set schedule constraints.

## Consequences

- One device can produce several image variants without duplicating credentials or
  destinations.
- Scheduling, active hours and filename patterns are independent per set.
- The form is longer, so sets are collapsible and only the first is open by default.
- Destination previews must render per set; the editor always shows the resolved paths
  for the current settings.
- An empty variant list still works for legacy data and tests, but normal app writes
  always create at least one variant.

## Alternatives

- Duplicate cameras per image variant: duplicates credentials and destination links.
- One URL list per camera without per-set schedules: cannot vary cadence or filenames.
- Unlimited sets: unnecessary complexity; three covers preview/archive/thumbnail use
  cases and keeps scheduling and UI bounded.
- Per-set destination links: multiplies configuration; camera-level destinations plus
  template context cover the common cases.
