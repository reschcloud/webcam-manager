# 0045 – Password-only sign-in with the form of pishow

- Status: accepted
- Date: 2026-12-26

## Context

There is one admin account, so a user name adds no protection (ADR 0029). ADR 0038, 0040
and 0041 brought the field back only because Strongbox offered no AutoFill on the iPhone.
The operator does not want the field.

The sibling project pishow has a password-only form without any user name field, and
Strongbox does offer AutoFill there. The earlier password-only form here differed in its
markup: the password input had no `id`, was nested in its `<label>` and came after hidden
inputs; 0.8.1 added an invisible user name field. How iOS recognises sign-in forms is not
documented; which difference matters is not proven.

## Decision

- Sign-in asks for and checks only `WCM_ADMIN_PASSWORD`. A `username` that is sent is
  ignored. `WCM_ADMIN_USER` is removed; a leftover line in `.env` is ignored.
- The form follows pishow: `<label for="password">` next to
  `<input id="password" name="password" type="password" autocomplete="current-password">`
  as the first field of the form, and no user name field, not even a hidden one. The
  hidden inputs `_csrf` and `next` come after it.
- Sessions and the "Stay signed in" cookie depend on the password fingerprint and
  `WCM_SESSION_VERSION` only.

## Consequences

- One thing to type and to configure; the update signs nobody out.
- The effect on AutoFill can only be checked on an iPhone. The "Stay signed in" checkbox
  and the hidden inputs remain as differences from pishow.

## Alternatives considered

- **Keep the user name field** – works with AutoFill, but asks for a value without use.
- **Invisible user name field** – shipped in 0.8.1 and replaced in 0.8.2: password
  managers then show a user name that the GUI does not have (ADR 0038).
