# 0038 – The sign-in form shows the user name admin

- Status: superseded by 0040
- Date: 2026-12-15

## Context

ADR 0029 removed the user name from the sign-in form because a single admin account gains
no protection from it. Password managers such as Strongbox need a user name field to
recognise a login form, so the form got an invisible field. Password managers then show
and fill a user name that people cannot see in the GUI, which is confusing (and some
managers do not fill fields that are hidden).

## Decision

- The sign-in form shows a user name field prefilled with `admin` (`autocomplete="username"`)
  above the password field.
- Sign-in still checks only the password. The server ignores the submitted user name, so
  existing clients, scripts and password-manager entries keep working.
- `WCM_ADMIN_USER` stays removed; there is still one fixed admin account (ADR 0009).

## Consequences

- Browser and iOS AutoFill recognize the form and show a user name that matches the GUI.
- Editing the user name field has no effect on sign-in; the spec and tests state this
  explicitly.

## Alternatives considered

- **Hidden user name field** – what 0.8.1 shipped; password managers show a user name the
  GUI does not, which confused users.
- **Reject other user names** – no security benefit with one account (ADR 0029), and it
  would break password-manager entries that store a different user name.
