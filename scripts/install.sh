#!/usr/bin/env bash
set -euo pipefail

umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET="${1:-}"

die() { echo "error: $*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || die "docker is required"
docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"

if [ -z "$TARGET" ]; then
    if [ -f "$SOURCE_DIR/docker-compose.yml" ]; then
        TARGET="$SOURCE_DIR"
    elif [ -n "${WCM_REPO_URL:-}" ]; then
        TARGET="${WCM_INSTALL_DIR:-$HOME/webcam-manager}"
        if [ -e "$TARGET" ] && [ ! -d "$TARGET/.git" ]; then
            die "$TARGET exists but is not a git checkout"
        fi
        if [ ! -d "$TARGET" ]; then
            echo "Cloning $WCM_REPO_URL into $TARGET"
            git clone --depth 1 "$WCM_REPO_URL" "$TARGET"
        fi
    else
        die "run from a checkout or set WCM_REPO_URL (optionally WCM_INSTALL_DIR)"
    fi
fi

if [ ! -d "$TARGET" ]; then
    : "${WCM_REPO_URL:?set WCM_REPO_URL to clone into a new directory}"
    git clone --depth 1 "$WCM_REPO_URL" "$TARGET"
fi

cd "$TARGET"
[ -f docker-compose.yml ] || die "$TARGET is not a webcam-manager checkout"

NEW_PASSWORD=""
if [ ! -f .env ]; then
    cp .env.example .env
    secret="$(openssl rand -hex 32)"
    NEW_PASSWORD="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 20)"
    tz="${WCM_TZ:-}"
    if [ -z "$tz" ]; then
        if [ -f /etc/timezone ]; then
            tz="$(cat /etc/timezone)"
        else
            tz="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)"
        fi
    fi
    host="${WCM_CERT_HOST:-localhost}"
    sed -i "s|^WCM_SECRET_KEY=.*|WCM_SECRET_KEY=${secret}|" .env
    sed -i "s|^WCM_ADMIN_PASSWORD=.*|WCM_ADMIN_PASSWORD=${NEW_PASSWORD}|" .env
    sed -i "s|^WCM_TZ=.*|WCM_TZ=${tz}|" .env
    sed -i "s|^WCM_CERT_HOST=.*|WCM_CERT_HOST=${host}|" .env
    chmod 600 .env
    echo "Created .env with random secrets."
else
    chmod 600 .env
    echo "Keeping existing .env."
fi

mkdir -p data certs
chmod 700 data certs
if [ ! -s certs/server.crt ] || [ ! -s certs/server.key ]; then
    ./scripts/gen-certs.sh certs "${WCM_CERT_HOST:-localhost}"
fi

echo "Building and starting the container..."
docker compose up -d --build

status="unknown"
for _ in $(seq 1 60); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' webcam-manager 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    sleep 2
done

port="${WCM_PUBLISH_PORT:-8443}"
if [ "$status" != "healthy" ]; then
    echo "Container did not become healthy (status: $status)." >&2
    docker compose logs --tail=80 webcam-manager >&2 || true
    exit 1
fi

echo
echo "Webcam Manager is running: https://localhost:${port}/"
admin_user="$(grep '^WCM_ADMIN_USER=' .env 2>/dev/null | cut -d= -f2- || true)"
echo "Admin user: ${admin_user:-admin}"
if [ -n "$NEW_PASSWORD" ]; then
    echo "Admin password: stored in .env (WCM_ADMIN_PASSWORD, mode 0600)."
    echo "Read it with: grep '^WCM_ADMIN_PASSWORD=' .env"
else
    echo "Admin password: see WCM_ADMIN_PASSWORD in .env"
fi
echo "Self-signed certificate: the browser will warn until you trust it or use a reverse proxy."
