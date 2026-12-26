# 0041 – The sign-in form does not prefill the user name

- Status: superseded by 0045
- Date: 2026-12-15

## Context

ADR 0040 prefilled the sign-in form with `WCM_ADMIN_USER`. Sign-in should look and
behave like an ordinary login form: both fields empty, the user or a password manager
fills them, and the server checks both values.

## Decision

- The sign-in form renders empty user name and password fields on every load, also
  after a failed attempt.
- The user name field keeps `autocomplete="username"`; the password field keeps
  `autocomplete="current-password"`. Sign-in checks `WCM_ADMIN_USER` and
  `WCM_ADMIN_PASSWORD` as described in ADR 0040.

## Consequences

- Password managers and people type the user name themselves; nothing in the GUI hints
  at `WCM_ADMIN_USER` before sign-in.
- The login spec in ADR 0040 stays unchanged except for the removed prefill.

## Alternatives considered

- **Prefill after a failed attempt** – convenient, but it is still prefilling; keep the
  form empty like the first load.
