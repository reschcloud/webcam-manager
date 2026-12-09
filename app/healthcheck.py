# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Container healthcheck: exit 0 when /healthz answers 200 (used by Dockerfile and compose.yaml).

Reads only the environment, never the database, so it is cheap to run every few seconds.
"""

from __future__ import annotations

import os
import ssl
import sys
import urllib.request


def main() -> int:
    port = os.environ.get("WCM_LISTEN_PORT", "8000")
    mode = os.environ.get("WCM_TLS") or os.environ.get("WCM_TLS_MODE") or "self-signed"
    scheme = "http" if mode == "off" else "https"
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # own self-signed certificate on 127.0.0.1
    try:
        with urllib.request.urlopen(
            f"{scheme}://127.0.0.1:{port}/healthz", context=context, timeout=5
        ) as response:
            return 0 if response.status == 200 else 1
    except Exception as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
