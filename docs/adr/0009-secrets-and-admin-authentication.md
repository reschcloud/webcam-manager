# 0009 – Secrets and admin authentication

- Status: accepted (sign-in and public dashboard changed by ADR 0029, admin password by ADR 0037)
- Date: 2026-11-28

## Context

Camera passwords/tokens, destination passwords/SSH keys and notification tokens must be
stored in SQLite. The GUI needs authentication without introducing a user database.

## Decision

- Derive separate keys from `WCM_SECRET_KEY` with HKDF (SHA-256, fixed salt):
  one for session signing, one for secret encryption.
- Encrypt secrets with Fernet. Decrypt during rotation with `MultiFernet`, using
  `WCM_SECRET_KEY_PREVIOUS` as an optional old key.
- Provide `python -m app.cli rotate-key` (key from a prompt or `--stdin`, at least 32
  characters) to re-encrypt all stored secrets.
- Single admin account from `WCM_ADMIN_USER` plus `WCM_ADMIN_PASSWORD` or a preferred
  scrypt hash (`python -m app.cli hash-password`).
- Session cookie signed with the derived session key, `HttpOnly`, `SameSite=Lax`,
  `Secure` configurable, session cleared on login.
- CSRF token on every POST. Login rate limit 5/minute per client IP. Proxy forwarding
  headers are trusted only from `WCM_TRUSTED_PROXIES`.
- Stored secrets are write-only in the UI; the value is never rendered.

## Consequences

- Copying the SQLite file alone does not reveal credentials.
- Losing or changing `WCM_SECRET_KEY` without the previous key makes secrets
  unreadable; the app fails loudly rather than using empty credentials.
- `.env` is part of a complete backup.
- A single admin account is sufficient for a self-hosted tool; no RBAC.

## Alternatives

- Plaintext secrets: unacceptable.
- OS keyring/secret manager: adds deployment dependencies.
- Password hashing with a library such as passlib: scrypt from the standard library is
  sufficient and avoids a dependency.
- Multiple users/RBAC: out of scope for 0.1.
