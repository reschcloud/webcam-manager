# Backlog

Open points and ideas. Done items are removed (the release notes record them); decisions
go into an ADR.

## Next

- [ ] **`.env` can end up empty (`setup.sh`):** `env_set` empties the file before it writes; a full
  disk or a power cut leaves it empty. Take over `env_set` from the project-template (standard
  1.10) and change the other `cat … >.env` (password hash) as well.
- [ ] **Interrupted backup blocks the rollback (`setup.sh`):** an incomplete `pre-update-*.tar.gz`
  keeps its final name and is picked first. `tar_restore` already refuses it, so no data is lost.
  Take over the `.partial` name from `tar_backup` in the project-template.
- [ ] **Clean up first (standard 1.10, section 3):** delete old backups and old images of this app
  before an update and check the free space: `check_backup_space`, `prune_backups`,
  `remove_old_images`, `enough_space` and the block in `cmd_update`.
- [ ] Camera offline state per parameter set or per camera: today one failing set marks the
  whole camera offline and the event names that set, while other sets may still work.
  Options: offline only when all enabled sets fail, a separate state per set, or only the
  first set decides. Not decided yet.

## Later

- [ ] Implicit FTPS is implemented but only explicit FTPS has automated tests; verify implicit
  mode against a real server.
- [ ] Remove orphaned remote `.wcm-part` files (local `.part` files are already cleaned).
- [ ] Recovery notification when a frozen (stale) camera image starts changing again.
- [ ] Persistent outbox for notifications that fail more than the in-task retries.
- [ ] Config export and import.
- [ ] Load test: 20 cameras for 24 hours.

## Ideas, not decided

- MJPEG first-frame extraction; cookie/form-login cameras; camera client certificates (mTLS).
- WebDAV/HTTP PUT and S3 destinations; archive bundles (zip/tar).
- Prometheus `/metrics`; daily digest notifications.
- Image overlays (timestamp, watermark); resize per destination.
- Fallback default "once when a latest file exists" instead of `every_slot`.

Not planned: multi-user/RBAC, video/RTSP recording, distributed workers, automatic ACME
certificates (use a reverse proxy).
