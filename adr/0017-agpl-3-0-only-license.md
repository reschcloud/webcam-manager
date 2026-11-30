# 0017 – AGPL-3.0-only license

- Status: superseded by `0020-eupl-1-2-license.md`
- Date: 2026-11-28
- Supersedes: the MIT decision in `PLAN.md` (never recorded as its own ADR)

## Context

Webcam Manager is a network-accessible service. The owner wants a strong copyleft
license that keeps modifications available when the software is offered to users over
a network. The earlier MIT license was a placeholder and does not provide that
protection.

## Decision

License the project under the **GNU Affero General Public License, version 3 only**
(`AGPL-3.0-only`).

- `LICENSE` contains the full AGPL-3.0 text plus the project copyright and SPDX
  identifier.
- `pyproject.toml` declares `license = "AGPL-3.0-only"`.
- `README.md` explains the network-use obligation and links to the source repository.
- Version 0.1.0 remains available under its original MIT license in the `v0.1.0` tag;
  versions from 0.1.1 onward are AGPL-3.0-only.

## Consequences

- Anyone who modifies Webcam Manager and lets others interact with it over a network
  must offer the corresponding source, including modifications.
- The source is already published at `https://github.com/reschcloud/webcam-manager`.
- The license is incompatible with incorporating code that is only GPL-2.0 or
  proprietary; dependencies must remain AGPL-compatible.
- Distributing container images does not remove the source-offer obligation; the
  repository and release notes point to the source.

## Alternatives

- MIT: permissive, but allows proprietary network deployments without source release.
- GPL-3.0: copyleft for distribution, but no explicit network-use clause.
- Apache-2.0: permissive and patent-granting, but no copyleft.
