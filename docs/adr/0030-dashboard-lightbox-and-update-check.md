# 0030 – Dashboard lightbox and release update check

- Status: accepted (update check superseded by 0033, signed-out tiles changed by 0036)
- Date: 2026-12-09

## Context

The camera cards on the dashboard are small. Viewers want to see an image larger and go
through all cameras. Operators also want to know when a new release is out without
watching GitHub.

## Decision

- Each camera card with an image has an MDI `arrow-expand` button. It opens a native
  `<dialog>` lightbox with the newest image, the camera name and its state. Buttons,
  the arrow keys and a horizontal swipe go to the previous or next camera (wrapping).
  The code is in `app.js` (CSP: no inline scripts). The buttons are looked up again at
  each step, because the auto refresh replaces them; after a refresh the open camera
  shows its newest image.
- `app/updatecheck.py` asks `api.github.com/repos/reschcloud/webcam-manager/releases/latest`
  90 s after start and then every 12 h (scheduler job `update-check`). The result is kept
  in memory only. The link is built from the version, never taken from the answer.
  Errors are logged at INFO and ignored.
- The footer shows the newer version only to the signed-in admin. The footer links to
  resch.cloud and the GitHub repository are shown on the public dashboard too; the
  running version stays admin-only.
- `WCM_UPDATE_CHECK=false` switches the check off (offline installations, privacy).

## Consequences

- The service makes one outbound HTTPS request to GitHub every 12 h by default. It sends
  no installation data except the User-Agent `webcam-manager/<version>`.
- After a restart, the note appears again after the first check (about 90 s).

## Alternatives

- Store the result in the database: not needed for a hint that is cheap to fetch again.
- Check from the browser: would need a CSP exception and would expose viewers' IPs to
  GitHub.
