# Backlog

Ideas that are not scheduled for a release yet. Add a short entry with status,
motivation and implementation notes; move it to `PLAN.md`/an ADR when it is picked up.

## Cameras without destinations

- **Status:** idea
- **Context:** Camera creation currently requires at least one enabled destination
  link (`app/web/cameras.py`, validation rejects an empty set). A fresh installation
  therefore has to create a destination before the first camera.
- **Wanted:** allow saving a camera with zero destinations, keep capturing and caching
  locally, and show a clear "no destination" warning in the camera list, dashboard and
  edit form. No transfers are queued while no link exists.
- **Later linking:** when a destination is added to an existing camera, only new
  snapshots should be uploaded by default. Backfilling cached history is a separate
  decision (needs a retention/selection policy and explicit action).
- **Implementation notes:** relax the `enabled_links` check in camera validation, add a
  warning state/badge, keep `enqueue_transfers()` returning an empty set, add tests for
  create/edit without destinations and for later linking.
