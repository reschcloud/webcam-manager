# 0008 – Failure detection, fallback images and notifications

- Status: accepted (outage and stale detection changed by ADR 0043)
- Date: 2026-11-28

## Context

A webcam that stops delivering should be visible on the web server and must alert an
operator. Replacing a live image after a single timeout would be wrong, and alerting on
every failed attempt would cause noise. Upload destinations can fail independently.

## Decision

Camera state machine:

- `consecutive_failures` reaches `failure_threshold` → offline, one event and one
  notification.
- While offline, fallback images are uploaded according to `fallback_mode`:
  `off`, `once` (latest filename at the transition) or `every_slot` (the expected
  archive and latest filename for each missed slot).
- Fallback files come from the camera's own uploaded image, else the global image from
  Settings (`data/fallback/default.jpg`), else they are generated from camera name and
  slot time. They are rendered on demand, not accumulated in the local cache. Settings
  and the camera page preview the effective image (`/settings/placeholder.jpg`,
  `/cameras/<id>/placeholder.jpg`).
- Recovery is recognized immediately for the state, but the recovery event and
  notification are emitted after `recovery_threshold` successful captures.
- Optional stale detection marks a camera when the same SHA-256 repeats
  `stale_threshold` times.
- Notifications are sent only on state transitions and can be muted per camera.
- Destinations have their own offline/recovery state and notifications, plus a
  `fallback_failed` event when a fallback upload fails permanently.

## Consequences

- The web server always has an image at the expected filename, including fixed names
  such as `current.jpg`.
- A single transient error does not replace a live image or page an operator.
- A dead camera that returns a frozen valid JPEG requires the optional stale detector.
- Fallback uploads consume bandwidth while offline; `once` reduces that.

## Alternatives

- Fallback on every failure: too aggressive and destroys good images.
- Keep the last good image: does not signal an outage.
- Notify on every failed attempt: alert fatigue.
