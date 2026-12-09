# 0022 – Pull prebuilt images from GHCR

- Status: superseded by 0032
- Date: 2026-12-03

## Context

`install.sh` built the container from the checked-out source on every install and
update. The release workflow already publishes multi-arch images to GHCR. Building on
the target host requires the full build toolchain, downloads Python packages again,
takes several minutes, and can fail for reasons unrelated to the Webcam Manager
release (base-image changes, missing build cache, slow network). Installation should be
fast and reproducible.

## Decision

- The default `docker-compose.yml` has no `build:` section and uses
  `ghcr.io/reschcloud/webcam-manager:<tag>` via `WCM_IMAGE`.
- `install.sh` checks out the requested release tag (default: latest `v*`), pins
  `WCM_IMAGE` to that tag in `.env`, sets `WCM_BUILD=0`, pulls the image and starts the
  container with `--no-build`.
- `--build` and `docker-compose.build.yml` remain available for development, forks and
  refs without a published image. The selected ref is still checked out first (by
  default the latest release tag; use `--ref main` for the development branch). A build
  uses `webcam-manager:local` and sets `WCM_BUILD=1`; scripts select the build override
  from that marker.
- Updates pull the target image before stopping the running container. Backups record
  the previous image and build marker, and rollback fetches that image before restoring
  the database and `.env`.
- Release tags remain the version boundary. Non-release refs require `--build`,
  because GHCR only publishes release tags.

## Consequences

- Installs and updates no longer need a working Docker build or package downloads.
- The installed source, Compose file and image tag always come from the same release.
- The GHCR package must be reachable and public (or the host must be logged in). Pull
  failures happen before the service is stopped.
- Local development must use the build override; a bare `docker compose up` pulls the
  published image instead of building local changes.
- `WCM_IMAGE` and `WCM_BUILD` in `.env` are installation state and are restored by
  rollback together with the secrets.

## Alternatives

- Keep building by default: slower and more fragile; the published image is unused.
- Use only `docker compose pull` without pinning: `latest` can drift from the checked
  out source and makes rollback ambiguous.
- Watchtower-style automatic updates: no health check or coordinated data backup.
