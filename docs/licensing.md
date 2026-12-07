# License compliance

Webcam Manager is licensed under the **European Union Public Licence v1.2 only**
(`EUPL-1.2`); see [`../LICENSE`](../LICENSE) and
[ADR 0020](../adr/0020-eupl-1-2-license.md). This page records the licence review for
the 0.1.4 release.

## Project code and assets

- All Python, Jinja template, CSS, JavaScript and shell code in this repository was
  written for Webcam Manager. There are no vendored JavaScript frameworks or web fonts.
- The GUI uses only icons from [Material Design Icons](https://pictogrammers.com/library/mdi/)
  (MDI 7.4.47, Pictogrammers, Apache-2.0). `app/web/icons.py` and
  `app/static/favicon.svg` contain the SVG path data of the icons that the GUI uses,
  with a source notice. Apache-2.0 is permissive and compatible with EUPL-1.2.
- The visual tokens in `app/static/style.css` are adapted from the author's
  [`microvms-acap`](https://github.com/reschcloud/microvms-acap) project. That project
  is AGPL-3.0-only and has no human contributor other than the copyright holder, so
  relicensing the adapted material is permitted.
- The container installs `fonts-dejavu-core` from Debian. DejaVu fonts are under the
  permissive Bitstream Vera licence; Debian ships the licence notice with the package.
- The repository does not contain camera images, vendor logos or other third-party
  media. Vendor snapshot URLs in the camera presets are factual interface
  information, not copied code or documentation.

## Direct dependencies

| Package | Licence | EUPL-1.2 compatibility |
|---|---|---|
| alembic | MIT | Permissive |
| apscheduler | MIT | Permissive |
| cryptography | Apache-2.0 OR BSD-3-Clause | Permissive |
| fastapi | MIT | Permissive |
| httpx | BSD-3-Clause | Permissive |
| itsdangerous | BSD-3-Clause | Permissive |
| jinja2 | BSD-3-Clause | Permissive |
| paramiko | LGPL-2.1 (or later) | Compatible licence in the EUPL appendix |
| pillow | MIT-CMU | Permissive |
| pydantic-settings | MIT | Permissive |
| python-multipart | Apache-2.0 | Permissive |
| scp | LGPL-2.1-or-later | Compatible licence in the EUPL appendix |
| sqlalchemy | MIT | Permissive |
| tzdata | Apache-2.0 | Permissive |
| uvicorn | BSD-3-Clause | Permissive |

Development and test dependencies:

| Package | Licence | EUPL-1.2 compatibility |
|---|---|---|
| pyftpdlib | MIT | Permissive |
| pyopenssl | Apache-2.0 | Permissive |
| pyright | MIT | Permissive |
| pytest | MIT | Permissive |
| pytest-asyncio | Apache-2.0 | Permissive |
| ruff | MIT | Permissive |

## Transitive dependencies

The installed tree also contains MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0,
PSF-2.0, MIT-0 and MPL-2.0 packages. Notable cases:

- `certifi` is MPL-2.0. MPL-2.0 is listed as a compatible licence in the EUPL
  appendix; the package is used unmodified.
- `bcrypt`, `pynacl`, `pyopenssl` and `opentelemetry-api` are Apache-2.0.
- `cffi` is MIT-0; `pyasynchat` and `pyasyncore` are PSF-2.0.
- No GPL-2.0-only, AGPL, SSPL, Commons Clause or proprietary package was found.

## Compatibility notes

- The EUPL-1.2 appendix lists GPL-2.0, GPL-3.0, AGPL-3.0, LGPL-2.1, LGPL-3.0,
  MPL-2.0, EPL-1.0, OSL-2.1, OSL-3.0, CeCILL-2.0, CeCILL-2.1, EUPL-1.1, EUPL-1.2,
  LiLiQ-R and LiLiQ-R+ as compatible licences. CC BY-SA 3.0 is listed for non-software
  works.
- MIT, BSD, Apache-2.0 and PSF-2.0 are permissive and can be combined with an EUPL
  work. Their copyright and attribution notices must be preserved.
- LGPL libraries are installed as separate, unmodified Python packages, so users can
  replace them. They are not statically linked into Webcam Manager.
- Packages from the `python:3.12-slim` base image (Debian, OpenSSL, util-linux,
  tzdata, fonts) are separate works under their own licences. They are not relicensed
  by this project; their notices remain in the image.
- Old releases keep the licence that shipped in their tag: 0.1.0 is MIT, 0.1.1 to
  0.1.3 are AGPL-3.0-only, and 0.1.4 and later are EUPL-1.2.

## Reproducing the check

The inventory can be regenerated from an installed development environment:

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/python - <<'PY'
from importlib.metadata import distributions

for dist in sorted(distributions(), key=lambda d: d.metadata["Name"].lower()):
    name = dist.metadata["Name"]
    licence = dist.metadata.get("License-Expression") or dist.metadata.get("License")
    if not licence or len(licence) > 80:
        licence = ", ".join(dist.metadata.get_all("Classifier") or [])
    print(f"{name:28} {dist.version:12} {licence}")
PY
```

Review the output for any copyleft or proprietary licence that is not in the EUPL
appendix before adding or upgrading a dependency.
