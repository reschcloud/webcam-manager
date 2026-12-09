# 0007 – Transfer protocols and atomic writes

- Status: accepted
- Date: 2026-11-28

## Context

Images must be delivered to FTPS, SFTP and SCP servers with password or SSH-key auth.
Consumers may read files while an upload is in progress, so partial files are
unacceptable. FTP server implementations differ in TLS requirements and rename
behavior.

## Decision

- FTPS via `ftplib.FTP_TLS`, explicit (`AUTH TLS`) and implicit (TLS from connect).
  Use UTF-8, passive mode by default, optional certificate verification and TLS
  session reuse on the data connection.
- SFTP and SCP via `paramiko`; `scp` for the SCP data channel.
- SSH keys: RSA, ECDSA and Ed25519, optional passphrase.
- Host keys: strict mode honors configured `known_hosts`; hosts that are not present
  are pinned on first use with a stored SHA-256 fingerprint. Later mismatches are
  rejected.
- Atomic upload: write `.<name>.<random>.wcm-part`, then rename. FTP falls back to
  delete-then-rename when the server refuses to overwrite. SCP creates directories and
  renames via SSH exec (`mkdir -p`, `mv -f`) so SCP-only servers work.
- `atomic_upload=false` is available for servers that forbid temp files or renames.
- Rendered remote paths must stay below the destination base directory; filenames must
  be plain basenames.

## Consequences

- Readers never see partial images (unless atomic uploads are disabled).
- Restricted SFTP-only or SCP-only servers are both covered.
- A shell is required for SCP directory creation and atomic rename.
- TOFU protects against later key changes, but the first connection is inherently
  trusted. Strict mode is available for high-security setups.

## Alternatives

- Plain FTP: not secure; out of scope.
- SFTP for SCP-only servers: often unavailable.
- Uploading directly (no temp file): simpler but produces broken images if interrupted.
