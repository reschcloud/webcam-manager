#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# Start the configured container image and verify the health and login endpoints.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD=0

usage() {
    cat <<'EOF'
Usage: ./scripts/smoke-test.sh [options]

Start the configured container image (pull if missing), wait for health, then check
/healthz and /login.

Options:
  --build          Build the image locally instead of pulling from GHCR
  -h, --help       Show this help and exit

Environment:
  WCM_PORT         Published port to probe (default: from .env, else 8443)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --build) BUILD=1; shift ;;
        --) shift; break ;;
        *) echo "error: unknown option: $1 (try --help)" >&2; exit 1 ;;
    esac
done
[ $# -eq 0 ] || { echo "error: unexpected argument: $1 (try --help)" >&2; exit 1; }

cd "$APP_DIR"

command -v docker >/dev/null 2>&1 || { echo "error: docker is required" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "error: docker compose v2 is required" >&2; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "error: curl is required" >&2; exit 1; }

if [ "$BUILD" -eq 1 ]; then
    docker compose -f compose.yaml -f compose.dev.yaml up -d --build
else
    docker compose up -d
fi

env_value() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1; }

status="unknown"
for _ in $(seq 1 60); do
    id="$(docker compose ps -q app 2>/dev/null | head -n 1)"
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    sleep 2
done
[ "$status" = "healthy" ] || { echo "container is not healthy: $status" >&2; exit 1; }

port="${WCM_PORT:-$(env_value WCM_PORT)}"
port="${port:-8443}"
scheme="https"
tls="$(env_value WCM_TLS)"
[ -n "$tls" ] || tls="$(env_value WCM_TLS_MODE)"
if [ "$tls" = "off" ]; then
    scheme="http"
fi

echo "Health: $(curl -kfsS "${scheme}://localhost:${port}/healthz")"
code="$(curl -kfsS -o /dev/null -w '%{http_code}' "${scheme}://localhost:${port}/login")"
[ "$code" = "200" ] || { echo "login page returned HTTP $code" >&2; exit 1; }
echo "Login page: HTTP $code"
echo "Smoke test passed."
