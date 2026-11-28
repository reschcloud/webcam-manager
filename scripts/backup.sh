#!/usr/bin/env bash
set -euo pipefail

umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$APP_DIR"

WITH_SNAPSHOTS=0
[ "${1:-}" = "--with-snapshots" ] && WITH_SNAPSHOTS=1

command -v docker >/dev/null 2>&1 || { echo "error: docker is required" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "error: docker compose v2 is required" >&2; exit 1; }

STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p data/backups
chmod 700 data/backups

RUN_USER="${WCM_PUID:-1000}:${WCM_PGID:-1000}"
if docker compose ps --status running --quiet webcam-manager 2>/dev/null | grep -q .; then
    docker compose exec -T --user "$RUN_USER" webcam-manager \
        python -m app.backup --output "backups/manual-${STAMP}.sqlite3"
else
    docker compose run --rm --user "$RUN_USER" --entrypoint python webcam-manager \
        -m app.backup --output "backups/manual-${STAMP}.sqlite3"
fi

if [ -f .env ]; then
    cp .env "data/backups/manual-${STAMP}.env"
    chmod 600 "data/backups/manual-${STAMP}.env"
fi

if [ "$WITH_SNAPSHOTS" -eq 1 ] && [ -d data/snapshots ]; then
    tar -czf "data/backups/manual-${STAMP}-snapshots.tar.gz" -C data snapshots
    echo "Snapshot archive: data/backups/manual-${STAMP}-snapshots.tar.gz"
fi

echo "Backup written to data/backups/manual-${STAMP}.*"
echo "Warning: .env contains the key needed to decrypt stored credentials. Store it securely."
