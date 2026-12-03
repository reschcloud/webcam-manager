# 0024 – SSH host keys pin on first use

- Status: accepted
- Date: 2026-12-03

## Context

Strict SSH host-key checking with an empty `known_hosts` rejected every new SFTP/SCP
destination on its first test. The fingerprint could only be pinned after a successful
connection, but strict mode refused the first connection. New installations therefore
had to uncheck *strict host key* explicitly, which is easy to miss and weakens the
default.

## Decision

- Keep `strict_host_key` enabled by default.
- In strict mode, load the configured `known_hosts` file and enforce it when the host
  is present. If the host is not present, use TOFU pinning: accept the key, store its
  SHA-256 fingerprint, and reject later mismatches.
- Non-strict mode also uses TOFU pinning but does not load `known_hosts`.
- The destination form and README describe the behavior as "pin on first use; honor
  known_hosts". The existing "reset pinned host key" action remains the explicit way to
  accept a legitimate key change.
- The fingerprint is stored after both the connection test and the first successful
  upload batch.

## Consequences

- A fresh SFTP/SCP target works on the first test without weakening the default.
- Configured `known_hosts` entries still take precedence and are never silently
  replaced.
- A previously pinned key is enforced even if the host is not in `known_hosts`.
- Users must still verify and reset the pin deliberately when a server key legitimately
  changes.

## Alternatives

- Default `strict_host_key=false`: works on first use but makes TOFU an implicit default
  again and loses `known_hosts` enforcement unless enabled manually.
- Auto-add keys to `known_hosts`: writes to a user-managed file and hides changes.
- Keep reject-by-default: forces every new destination through an explicit opt-out.
