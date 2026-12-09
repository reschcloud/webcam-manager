# 0018 – Security and recovery hardening pass

- Status: accepted
- Date: 2026-11-28

## Context

Four independent reviews (security, performance, stability, UI) found failure modes
that only appear under real operational pressure: insecure defaults, token leakage in
logs, unsafe redirects, stale queued uploads, filename collisions, payload deletion
before commit, update backups that miss payloads, and a cleanup job holding the SQLite
writer lock. All were verified in source or isolated reproductions.

## Decision

Fail closed and prefer a safe failure over a silent one:

- Refuse startup with default/short `WCM_SECRET_KEY` or a default/short admin
  password unless `WCM_ALLOW_INSECURE_DEFAULTS=true` (development only).
- Tag sessions with `WCM_SESSION_VERSION`; changing it invalidates all sessions.
- Redact query values and Telegram bot tokens from HTTP library logs and keep
  `httpx`/`httpcore` at WARNING.
- Verify SMTP TLS certificates in both SSL and STARTTLS modes; reject authentication
  in plaintext SMTP mode.
- Follow camera redirects only within the same origin and never HTTPS→HTTP.
- Take the rightmost untrusted address from a proxy chain; ignore forwarding headers
  from untrusted peers and bound the login rate-limit table.
- Create `.env`, backups and managed keys with mode `0600`; stop printing the admin
  password from the installer.
- Make SSH host-key checking strict by default: enforce configured `known_hosts`
  entries and pin unknown hosts on first use (see ADR 0024).

Make queue and storage recovery-safe:

- Give every payload a collision-free local path (short suffix on real collisions).
- Store `age_anchor` separately from `created_at` so manual retries get a fresh expiry
  window without breaking FIFO ordering.
- Track `claimed_at`, recover stale `in_progress` claims at runtime, and drain bounded
  batches so healthy interval destinations catch up.
- Flush supersession before claiming, reject stale `latest` retries when a newer
  version already exists, and expire work before dispatch.
- Commit terminal transfer state before unlinking payloads; do the same for camera
  deletion and retention. Run cleanup's filesystem scan outside the write transaction.
- Keep retryable payloads when enforcing the cache quota; the quota is a soft limit.
- Never delete the existing remote file when an atomic FTPS rename fails; use
  non-atomic upload if the server cannot replace files.
- Archive the complete `data/` directory (DB, snapshots, fallback images) plus `.env`
  for updates; stop the container first and restore all parts on rollback.
- Regenerate expired self-signed certificates, invoke the helper with Bash, and verify
  that the runtime UID can read the key before privilege drop.

## Consequences

- Existing deployments with a short/default secret must set strong values before
  upgrading; the app refuses to start instead of running weakly protected.
- Updates take downtime proportional to `data/` size and need enough free space for
  one archive.
- Strict SSH destinations need `known_hosts` or a confirmed fingerprint; existing
  destinations keep their stored opt-in value.
- The cache quota may be exceeded by payloads kept for retry; retention still removes
  them eventually.
- `latest` uploads are safer but may wait behind an older archive retry to preserve
  order.

## Alternatives

- Warn-only startup checks: the reviewed default deployment would remain exposed.
- Keep trust-on-first-use as default: simpler onboarding, weaker first-contact
  security.
- Online-only DB backup: cannot provide a rollback point for payloads.
- Delete-then-rename FTPS fallback: risks removing the last good image.
