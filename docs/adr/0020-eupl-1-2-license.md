# 0020 – EUPL-1.2 license

- Status: accepted
- Date: 2026-11-30
- Supersedes: `0017-agpl-3-0-only-license.md`

## Context

Webcam Manager was licensed under AGPL-3.0-only from version 0.1.1. The owner now wants
the **European Union Public Licence, version 1.2** (EUPL-1.2): a European copyleft
licence that is available in all EU languages and explicitly compatible with several
other copyleft licences.

Before the change, the source tree and dependency set were reviewed for licence
compatibility:

- All Python, template, CSS, JavaScript and shell code in the repository was written
  for Webcam Manager. No third-party source files or frontend libraries are vendored.
- Direct and transitive dependencies use MIT, BSD, Apache-2.0, MPL-2.0, PSF-2.0,
  MIT-CMU and LGPL-2.1 licences. The only reciprocal dependencies are LGPL-2.1
  (`paramiko`, `scp`) and MPL-2.0 (`certifi`); both are listed as compatible in the
  EUPL appendix.
- No GPL-2.0-only, AGPL, SSPL, Commons Clause or proprietary dependency was found.
- The DejaVu fonts installed by the container are under the permissive Bitstream Vera
  licence.
- The calm UI tokens are adapted from the owner's `microvms-acap` project, which is
  AGPL-3.0-only and has no human contributor other than the copyright holder.
  Relicensing that material is therefore permitted.

The full audit is recorded in `THIRD_PARTY_NOTICES.md`.

## Decision

License Webcam Manager under the **European Union Public Licence, version 1.2 only**
(`EUPL-1.2`).

- `LICENSE` contains the full EUPL-1.2 text plus the project copyright notice and the
  SPDX identifier.
- `pyproject.toml` declares `license = "EUPL-1.2"`.
- `README.md` explains the copyleft obligation and links to the source repository.
- The web interface links to the source repository in its footer, so users of a
  running instance can find the corresponding source.
- `THIRD_PARTY_NOTICES.md` records the dependency licence audit.
- Versions up to 0.1.3 remain available under their original licences in their tags;
  version 0.1.4 and later are EUPL-1.2.

## Consequences

- Distribution or communication of the work or derivative works must be under
  EUPL-1.2, or under a compatible licence as allowed by Article 5.
- The source code must be provided or its repository indicated when the work is
  distributed or communicated. The repository is public, and the UI footer links to
  it.
- The current LGPL-2.1 and MPL-2.0 dependencies remain compatible. Future
  dependencies must be checked against the EUPL appendix before they are added.
- The licence is incompatible with incorporating code that is only GPL-2.0, SSPL,
  Commons Clause or proprietary; such code must not be added.
- Container images include the `LICENSE` file. GitHub releases and GHCR tags point to
  the public source repository.

## Alternatives

- Keep AGPL-3.0-only: strong network copyleft, but not the desired EU licence.
- GPL-3.0: copyleft for distribution, but no explicit network-use clause.
- Apache-2.0 or MIT: permissive and patent-granting (Apache-2.0), but no copyleft.
- EUPL-1.2-or-later: would allow future EUPL versions; the project pins 1.2 only so
  the licence decision stays explicit.
