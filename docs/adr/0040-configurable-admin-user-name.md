# 0040 – The admin user name is configurable via WCM_ADMIN_USER

- Status: accepted (prefill changed by 0041)
- Date: 2026-12-15

## Context

ADR 0029 removed the user name because a single account gains no protection from it.
Then password managers such as Strongbox did not recognise the sign-in form, and when a
user name field was shown, users expected the name they type to be checked and
configurable. A fixed, ignored `admin` field is confusing: a password manager may fill
a different user name, and the GUI never explains why it does not matter.

## Decision

- The admin user name is `WCM_ADMIN_USER` in `.env`, plain text, default `admin`. It is
  trimmed on start and must not be empty or longer than 128 characters.
- The sign-in form shows the configured user name prefilled and checks both the user
  name and the password. Wrong user name and wrong password return the same message.
- Sessions store the configured user name; a changed `WCM_ADMIN_USER` signs everyone out.
  The "Stay signed in" cookie also contains the user name and becomes invalid.
- There is still one admin account (ADR 0009); the user name is not a secret and does
  not replace the password.

## Consequences

- Password-manager entries contain the configured user name and work after changing it
  only with a new entry.
- Operators who need to rename the login field can do so in `.env`; existing
  installations keep working with the default `admin` and their old `WCM_ADMIN_USER`
  values are read again.
- Changing the user name ends all sessions like changing the password.

## Alternatives considered

- **Ignore the user name field** – what 0.8.1 did; confusing and does not match user
  expectations.
- **Hide the user name field** – password managers still show or fill it, or do not
  recognise the form at all.
- **Separate user database** – unnecessary for a single-admin self-hosted service.
