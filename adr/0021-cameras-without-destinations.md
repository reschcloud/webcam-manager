# 0021 – Cameras without destinations

- Status: accepted
- Date: 2026-12-03

## Context

Camera creation required at least one enabled destination link. A fresh installation
therefore had to create and configure a destination before the first camera, even
though the capture pipeline, local cache and preview route work independently of
uploads. Users also want to check a camera's live preview before deciding where its
images should go.

## Decision

- A camera may be saved with zero destination links.
- Such a camera still captures on its schedule, writes snapshots to the local cache,
  updates health/stats and serves its latest snapshot through the authenticated
  `/cameras/{id}/latest.jpg` preview route.
- `enqueue_transfers()` returns an empty set while no enabled link exists, so no
  transfers are queued and no destination worker is woken.
- The camera list, dashboard and edit form mark cameras without an enabled destination
  with a warning badge; the edit form shows the latest preview and a "Capture now"
  button that works without a destination.
- Enabling a destination on an existing camera affects only snapshots captured after
  the change. Cached history is not backfilled automatically; backfilling remains a
  separate decision.

## Consequences

- The first camera can be created immediately and previewed before any destination
  exists.
- Local storage usage grows while no destination is assigned; normal snapshot
  retention and the cache quota apply.
- Users need the warning badge/notice to understand that images are not being uploaded.
- Later linking is unsurprising: no old images are uploaded by accident.

## Alternatives

- Keep requiring a destination: blocks onboarding and preview testing.
- Require a "local only" destination type: extra configuration for no upload target.
- Backfill cached snapshots when a destination is linked: can upload stale images
  unexpectedly and needs an explicit selection/retention policy.
