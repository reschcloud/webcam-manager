# 0039 – "Stay signed in" extends the sign-in with a separate cookie

- Status: accepted
- Date: 2026-12-15

## Context

The session has an absolute lifetime of `WCM_SESSION_MAX_AGE` (12 hours by default,
ADR 0018). People who use the GUI daily have to sign in again every 12 hours, even on
their own device. A "stay signed in" option is common, but the normal session should
still end after 12 hours when the option is not checked.

The session cookie is a signed Starlette `SessionMiddleware` cookie with one fixed
lifetime. A second, longer-lived cookie keeps the two choices separate.

## Decision

- The sign-in form has a checkbox **Stay signed in** (unchecked by default).
- Checked: besides the normal `wcm_session` cookie, the service sets a signed
  `wcm_remember` cookie (itsdangerous `URLSafeTimedSerializer`, own key derived from
  `WCM_SECRET_KEY`). It contains the password fingerprint and `WCM_SESSION_VERSION` and
  is valid for `WCM_REMEMBER_MAX_AGE` (30 days by default).
- When `wcm_session` is missing or expired and `wcm_remember` is valid, the middleware
  rebuilds the session from it (same user, password fingerprint, session version and
  original sign-in time). The restored session keeps the original absolute lifetime.
- Without the checkbox, the session ends after `WCM_SESSION_MAX_AGE` as before; signing
  in without it deletes an existing `wcm_remember` cookie.
- Sign-out and a changed password or `WCM_SESSION_VERSION` invalidate the cookie. Invalid
  or expired remember cookies are cleared on the next request.
- Both lifetimes are set with `WCM_SESSION_MAX_AGE` / `WCM_REMEMBER_MAX_AGE` in seconds.

## Consequences

- A remembered device stays signed in for 30 days without weekly re-authentication.
- The remember cookie is an additional credential. It is `HttpOnly`, `SameSite=Lax`,
  `Secure` when configured, and becomes useless after sign-out, password change,
  session-version change or secret-key rotation. Like any stateless cookie, a copy
  captured before sign-out stays valid until expiry or until one of those changes.
- Restoring the session generates a new CSRF token; a form opened before the 12-hour
  session cookie expired must be reloaded once.

## Alternatives considered

- **Only extend `WCM_SESSION_MAX_AGE`** – no choice per sign-in, and the short lifetime
  would be lost.
- **Server-side session store** – lets tokens be revoked individually, but adds a table
  and cleanup for a single-admin self-hosted app whose other cookies are stateless too.
- **Longer sliding cookie without absolute lifetime** – contradict ADR 0018.
