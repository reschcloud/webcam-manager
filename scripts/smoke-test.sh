#!/usr/bin/env bash
# Build the running container and verify the health and login endpoints.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

usage() {
    cat <<'EOF'
Usage: ./scripts/smoke-test.sh [options]

Rebuild and start the container, wait for health, then check /healthz and /login.

Options:
  -h, --help       Show this help and exit

Environment:
  WCM_PUBLISH_PORT Port to probe (default: 8443)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --) shift; break ;;
        *) echo "error: unknown option: $1 (try --help)" >&2; exit 1 ;;
    esac
done
[ $# -eq 0 ] || { echo "error: unexpected argument: $1 (try --help)" >&2; exit 1; }

cd "$APP_DIR"

command -v docker >/dev/null 2>&1 || { echo "error: docker is required" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "error: docker compose v2 is required" >&2; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "error: curl is required" >&2; exit 1; }

docker compose up -d --build

status="unknown"
for _ in $(seq 1 60); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' webcam-manager 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    sleep 2
done
[ "$status" = "healthy" ] || { echo "container is not healthy: $status" >&2; exit 1; }

port="${WCM_PUBLISH_PORT:-8443}"
scheme="https"
if grep -q '^WCM_TLS_MODE=off' .env 2>/dev/null; then
    scheme="http"
fi

echo "Health: $(curl -kfsS "${scheme}://localhost:${port}/healthz")"
code="$(curl -kfsS -o /dev/null -w '%{http_code}' "${scheme}://localhost:${port}/login")"
[ "$code" = "200" ] || { echo "login page returned HTTP $code" >&2; exit 1; }
echo "Login page: HTTP $code"
echo "Smoke test passed."
