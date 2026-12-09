# 0033 – Update check following the project standard

- Status: accepted
- Date: 2026-12-09

## Context

ADR 0030 added a check for new releases (every 12 h, footer note for the admin). The
project standard (section 4) asks for: at most one request a day, a switch in the GUI and
in the environment, "check now", no check in development builds, the update command in
the hint, and a hint that can be hidden per version.

## Decision

- `app/updatecheck.py` asks `api.github.com/repos/reschcloud/webcam-manager/releases/latest`.
  The scheduler calls it every hour; it returns at once while the last answer is younger
  than 24 h. Request: only the usual headers and `User-Agent: webcam-manager/<version>`.
  Errors are logged at INFO; the last result stays.
- It never runs when the version is not `X.Y.Z` (local build `dev`) or with
  `WCM_UPDATE_CHECK=false`. The switch in Settings → Updates stops the daily check;
  "Check now" works while the environment allows it.
- The result is kept in memory. The switch and the hidden version are settings in the
  database (`update_check`, `update_dismissed`).
- The footer shows the installed version with a dot when a newer one exists. The hint
  shows the version (link to the release page, built from the version), the command
  `./setup.sh update` and a button that hides it until the next version.
- **Deviation:** the version and the hint are shown only to the signed-in admin. The
  dashboard is public (ADR 0029), and a version number tells an attacker which known
  vulnerabilities apply.

## Consequences

- At most one outbound request a day per installation.
- After a restart the hint appears after the first check (about 90 s).
- Supersedes the update-check part of ADR 0030.

## Alternatives considered

- **Check in the browser:** needs a CSP exception and exposes viewers to GitHub.
- **Show the version publicly as the standard suggests:** see the deviation above.
