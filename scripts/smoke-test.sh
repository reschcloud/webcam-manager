#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$APP_DIR"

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
