# 0016 – Release tags, GitHub releases and GHCR images

- Status: superseded by 0031
- Date: 2026-11-28

## Context

The project is installed from GitHub and updated by checking out release tags, but
there was no release process: no version boundary, no release notes, and no published
container image. A local `gh` CLI or API token is not always available; the GitHub
repository remote is accessed over SSH.

## Decision

- The Git tag `vX.Y.Z` is the release boundary.
- `scripts/release.sh <version>` requires a clean worktree and an existing
  `docs/release-notes/<version>.md`, updates the version in `app/__init__.py` and
  `pyproject.toml`, commits if needed, creates an annotated tag and pushes the branch
  and tag.
- Pushing a `v*` tag triggers `.github/workflows/release.yml`:
  - a `release` job creates a GitHub release using the version's release notes file,
  - an `image` job builds and pushes `linux/amd64` and `linux/arm64` images to
    `ghcr.io/reschcloud/webcam-manager` with both the version tag and `latest`.
- The release and image jobs are independent. A failed image build does not prevent
  the source release and release notes from being published.
- No local API token is needed: the pushed tag is the trigger and the workflow uses
  the repository's `GITHUB_TOKEN`.

## Consequences

- `update.sh` can keep tracking release tags; the tag, version fields and release
  notes stay in sync.
- Release notes are mandatory; a tag without them fails the workflow.
- The first push of a tag publishes a public release record and a container image.
- GHCR package visibility is a repository/package setting, not controlled by the
  workflow.
- Multi-arch image builds take longer than the test suite but run only on tags.

## Alternatives

- Manual GitHub release via `gh`: needs a local token and is easy to forget.
- Source-only tags without a workflow: no release notes or prebuilt image.
- Build images on every push: too slow and not a release boundary.
