#!/usr/bin/env bash
# Create a consistent online SQLite backup plus a copy of .env.
set -euo pipefail

umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

usage() {
    cat <<'EOF'
Usage: ./scripts/backup.sh [options]

Create a consistent online SQLite backup and copy .env into data/backups/.

Options:
  --with-snapshots     Also archive data/snapshots/ (can be large)
  -h, --help           Show this help and exit

The backup is written to data/backups/manual-<timestamp>.*.
Store the .env copy securely: it contains the key needed to decrypt stored
camera and destination credentials.
EOF
}

WITH_SNAPSHOTS=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-snapshots) WITH_SNAPSHOTS=1; shift ;;
        -h|--help) usage; exit 0 ;;
        --) shift; break ;;
        *) echo "error: unknown option: $1 (try --help)" >&2; exit 1 ;;
    esac
done
[ $# -eq 0 ] || { echo "error: unexpected argument: $1 (try --help)" >&2; exit 1; }

cd "$APP_DIR"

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
    command -v tar >/dev/null 2>&1 || { echo "error: tar is required for --with-snapshots" >&2; exit 1; }
    tar -czf "data/backups/manual-${STAMP}-snapshots.tar.gz" -C data snapshots
    echo "Snapshot archive: data/backups/manual-${STAMP}-snapshots.tar.gz"
fi

echo "Backup written to data/backups/manual-${STAMP}.*"
echo "Warning: .env contains the key needed to decrypt stored credentials. Store it securely."
