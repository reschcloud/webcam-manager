# 0043 – One outage lasts until its reported recovery

- Status: accepted
- Date: 2026-12-23
- Changes: [0008](0008-failure-detection-fallback-and-notifications.md),
  [0025](0025-camera-parameter-sets.md)

## Context

The first good capture ends the offline state of a camera (ADR 0008), but the recovery is
reported only after `recovery_threshold` good captures. A failure between the two started a
new outage with a new notification. With two parameter sets, one good and one broken, and
the default thresholds, each capture of the broken set sent a notification.

Unchanged images were counted for each camera. The images of two sets are different, so the
counter always started again and a frozen camera with several sets was never found.

## Decision

- An outage lasts until its recovery event. A failure before that event belongs to the same
  outage: the camera can be offline again, but there is no new event.
- The recovery is reported after `recovery_threshold` good captures in sequence, and only
  if the last capture of every other active set did not fail.
- A failure during the recovery below `failure_threshold` starts the count of the good
  captures again. The recovery is still reported later.
- Unchanged images are counted for each parameter set (`camera_variants.is_stale`,
  `last_sha256`, `identical_count`). The camera is "unchanged" while one of its active sets
  is. A camera without sets uses the columns of the camera.

## Consequences

- One notification for each outage and one for each recovery, also with several sets.
- While one set fails, the shown state of the camera still changes between offline and
  recovering. Whether the offline state belongs to the camera or to each set is still open
  (`docs/backlog.md`).

## Alternatives considered

- **Offline state for each set** – changes the GUI, the statistics and the placeholder
  logic; not decided yet.
- **Limit the notifications by time** – hides a real second outage.
