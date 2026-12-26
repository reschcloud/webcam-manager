# 0046 – Passkeys in addition to the password

- Status: accepted
- Date: 2026-12-27

## Context

Sign-in needs the password from `.env` (ADR 0045). On a phone, a passkey (Face ID,
fingerprint, device PIN or a password manager) is quicker and cannot be phished. The password
must always keep working, so that nobody is locked out. Browsers permit passkeys only on a
domain name with HTTPS and a certificate that they trust.

## Decision

- **Passkeys are optional and additional.** `WCM_ADMIN_PASSWORD` always works.
- **Server:** the library `webauthn` checks the answers (`app/passkeys.py`), table `passkeys`.
  Passkeys are discoverable, and user verification is required.
- **Domain without a setting:** the domain comes from the `Origin` header, which the browser
  sets and a reverse proxy does not change. It is stored with the passkey. IP addresses and
  plain HTTP (except `localhost`) are refused.
- **Challenges** are kept in memory, valid once and for 5 minutes. The app runs as one process.
- **A new passkey needs the password again**, so that an open session is not sufficient to
  create a lasting way in.
- **A new password ends the sessions but keeps the passkeys** (operator's decision).
- **Deleting a passkey** ends the sessions that it started, except the current one. Sessions
  and the "Stay signed in" cookie (ADR 0039) are signed cookies without a server-side list.
  Both store the credential ID, and each request checks that the passkey still exists. The row
  ID is not used: SQLite can give it to a new passkey. For the current device, the "Stay
  signed in" cookie is written again without the passkey and keeps the time of the sign-in.
- **Passkeys and passwords share the sign-in limit.**
- **Sign-in page:** a separate button, shown only if a passkey exists for the domain. The
  password field stays as in ADR 0045. "Stay signed in" applies to passkeys too.

## Consequences

- After a possible break-in, a new password is not sufficient: examine the passkeys too.
- After a change of the domain, passkeys must be added again; Settings shows their domain.
- With the default self-signed certificate, passkeys work only on devices that trust it.
- `GET /login/passkey` tells anyone if a passkey exists for a domain. This is accepted.
- New runtime dependencies: `webauthn` with `pyOpenSSL`, `cbor2` and `pyasn1`.
- Adding and using passkeys needs JavaScript; deleting them and the password do not.

## Alternatives considered

- **Suggestions in the password field (`autocomplete="… webauthn"`)** – changes the field whose
  AutoFill ADR 0045 is about; possible later.
- **Domain as a setting in `.env`** – one more value that can be wrong, without more security.
- **Delete passkeys when the password changes** – safer after a break-in, but all devices must
  be set up again after each change.
- **Own signature check** – too easy to get wrong.
