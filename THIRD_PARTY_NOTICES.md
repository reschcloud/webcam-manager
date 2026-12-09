# Third-party notices

Webcam Manager itself is licensed under the EUPL-1.2 (see [LICENSE](LICENSE)). It ships the
following third-party components. Their license texts are in the listed locations and are
included in every container image.

| Component | Version | License | License text |
|---|---|---|---|
| [Material Design Icons](https://pictogrammers.com/library/mdi/) (Pictogrammers, `@mdi/js`): SVG path data in `app/web/icons.py` and `app/static/favicon.svg` | 7.4.47 | Apache-2.0 | `LICENSES/Apache-2.0.txt` |
| DejaVu fonts (Debian package `fonts-dejavu-core`, used to render placeholder images) | from the Debian base image | Bitstream-Vera AND LicenseRef-DejaVu-public-domain | `/usr/share/doc/fonts-dejavu-core/copyright` in the image |

Libraries that are installed as dependencies at build time:

- **Python packages** are listed with version and license in
  [docs/third-party-python.md](docs/third-party-python.md), generated from
  `requirements.lock` by `scripts/third_party_licenses.py`. Their license texts are part of
  each package in the image (`site-packages/<package>-<version>.dist-info/`).
- **Debian packages** of the `python:3-slim` base image (OpenSSL, util-linux, tzdata, …) are
  separate works under their own licenses; their notices are in `/usr/share/doc/` in the
  image.

## Compatibility with the EUPL-1.2

- MIT, BSD, Apache-2.0, PSF-2.0 and MIT-0 are permissive; their notices are kept.
- `paramiko` and `scp` (LGPL-2.1) and `certifi` (MPL-2.0) are licenses the EUPL appendix
  lists as compatible. They are installed as separate, unmodified packages that users can
  replace.
- The visual tokens in `app/static/style.css` are adapted from the author's own
  `microvms-acap` project and relicensed by the copyright holder.
- No GPL-2.0-only, AGPL, SSPL, Commons Clause or proprietary package is shipped. Check
  `docs/third-party-python.md` for such licenses before adding or upgrading a dependency.
- Releases before 0.1.4 kept the license that shipped in their tag: 0.1.0 MIT, 0.1.1 to
  0.1.3 AGPL-3.0-only.
