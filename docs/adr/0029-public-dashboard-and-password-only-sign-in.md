# 0029 – Public dashboard and password-only sign-in

- Status: accepted (password-only sign-in changed by ADR 0040, restored by ADR 0045)
- Date: 2026-12-09

## Context

The dashboard shows the camera images and their state. People who only look at the
webcams should not need the admin password. There is only one admin account
(ADR 0009), so a user name adds no protection: anyone who knows the password knows the
only valid user name.

## Decision

- `/` (dashboard) and `/cameras/<id>/latest.jpg` are public, read-only routes. All other
  pages and every POST except `/login` still require a session.
- Without a session, the dashboard shows the status line, the issue labels with the
  camera names and the camera cards (image, state, availability). It does not show issue
  details, events, free disk space or links to admin pages, because those can contain
  host names, server errors and configuration.
- Sign-in asks only for the password. `WCM_ADMIN_USER` is removed; an old value in
  `.env` is ignored. The session stores the fixed user `admin`.

## Consequences

- Anyone who can reach the service sees the newest camera images. Operators who need
  private images must keep the service on a private network or behind a proxy with
  access control.
- Rate limiting, CSRF and the password strength checks are unchanged.

## Alternatives

- A setting to switch the public dashboard on or off: possible later; not needed now.
- Keep the user name: no security benefit with a single account.
