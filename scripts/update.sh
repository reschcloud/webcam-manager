#!/usr/bin/env bash
set -euo pipefail

umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$APP_DIR"

REF=""
ROLLBACK=0
ALLOW_DIRTY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --ref) REF="${2:-}"; shift 2 ;;
        --rollback) ROLLBACK=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        *) echo "unknown argument: $1" >&2; exit 1 ;;
    esac
done

die() { echo "error: $*" >&2; exit 1; }

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not a git checkout"
command -v docker >/dev/null 2>&1 || die "docker is required"
docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"
command -v tar >/dev/null 2>&1 || die "tar is required"

if [ "$ROLLBACK" -eq 0 ] && [ "$ALLOW_DIRTY" -eq 0 ] && [ -n "$(git status --porcelain)" ]; then
    die "working tree is dirty; commit/stash changes or pass --allow-dirty"
fi

running() {
    docker compose ps --status running --quiet webcam-manager 2>/dev/null | grep -q .
}

stop_service() {
    docker compose stop webcam-manager >/dev/null 2>&1 || return 1
    ! running
}

wait_healthy() {
    local status="unknown"
    for _ in $(seq 1 90); do
        status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' webcam-manager 2>/dev/null || true)"
        [ "$status" = "healthy" ] && return 0
        sleep 2
    done
    echo "container did not become healthy (status: $status)" >&2
    docker compose logs --tail=100 webcam-manager >&2 || true
    return 1
}

SERVICE_STOPPED=0
restart_on_error() {
    local rc=$?
    if [ "$SERVICE_STOPPED" -eq 1 ]; then
        echo "restarting the previous container after an error" >&2
        docker compose up -d >/dev/null 2>&1 || true
    fi
    return "$rc"
}
trap restart_on_error EXIT

restore_payloads_compat() {
    local backup_dir="$1"
    if [ -d "$backup_dir/payloads" ]; then
        mkdir -p data/snapshots
        cp -a "$backup_dir/payloads/." data/snapshots/
        echo "Payloads restored from $backup_dir/payloads"
    fi
}

if [ "$ROLLBACK" -eq 1 ]; then
    mkdir -p data/backups
    BACKUP_DIR="$(find data/backups -maxdepth 1 -type d -name 'update-*' ! -name '*.rolled-back' | sort | tail -n 1)"
    [ -n "$BACKUP_DIR" ] || die "no update backup found under data/backups"
    TARGET="$(cat "$BACKUP_DIR/commit.txt")"
    echo "Rolling back to $TARGET (backup: $BACKUP_DIR)"

    stop_service || die "could not stop the container; refusing to replace the database"
    SERVICE_STOPPED=1

    git checkout --detach "$TARGET"

    if [ -f "$BACKUP_DIR/data.tar.gz" ]; then
        rm -rf data/snapshots data/fallback
        rm -f data/webcam-manager.sqlite3 data/webcam-manager.sqlite3-wal data/webcam-manager.sqlite3-shm
        tar -xzf "$BACKUP_DIR/data.tar.gz" -C data
        echo "Data directory restored from $BACKUP_DIR/data.tar.gz"
    else
        # Backups created before the full-data archive are still usable.
        if [ -f "$BACKUP_DIR/pre-update.sqlite3" ]; then
            cp "$BACKUP_DIR/pre-update.sqlite3" data/webcam-manager.sqlite3
            rm -f data/webcam-manager.sqlite3-wal data/webcam-manager.sqlite3-shm
            echo "Database restored from $BACKUP_DIR/pre-update.sqlite3"
        fi
        restore_payloads_compat "$BACKUP_DIR"
    fi

    if [ -f "$BACKUP_DIR/env" ]; then
        cp "$BACKUP_DIR/env" .env
        chmod 600 .env
    fi

    docker compose up -d --build
    SERVICE_STOPPED=0
    if wait_healthy; then
        mv "$BACKUP_DIR" "${BACKUP_DIR}.rolled-back"
        echo "Rollback complete."
    else
        die "rollback container is not healthy"
    fi
    exit 0
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="data/backups/update-${STAMP}"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
PREV_COMMIT="$(git rev-parse HEAD)"
printf '%s\n' "$PREV_COMMIT" > "$BACKUP_DIR/commit.txt"
if [ -f .env ]; then
    cp .env "$BACKUP_DIR/env"
    chmod 600 "$BACKUP_DIR/env"
fi
echo "Previous commit: $PREV_COMMIT"
echo "Backup directory: $BACKUP_DIR"

# Stop workers before taking the recovery point so no transfer can delete a
# payload between the DB backup and the restart.
if running; then
    stop_service || die "could not stop the container before backup"
    SERVICE_STOPPED=1
fi

if [ -d data ]; then
    echo "Archiving data/ (database and payloads)..."
    tar --exclude='./backups' -czf "$BACKUP_DIR/data.tar.gz" -C data .
else
    die "data/ directory is missing; refusing to update without a recovery point"
fi
[ -s "$BACKUP_DIR/data.tar.gz" ] || die "data archive is empty; refusing to update"

echo "Fetching updates..."
git fetch --tags --force

if [ -z "$REF" ]; then
    REF="$(git tag --sort=-v:refname | head -n 1 || true)"
fi

if [ -n "$REF" ]; then
    echo "Checking out $REF"
    git checkout --detach "$REF"
else
    echo "No release tag found; pulling the current branch"
    git pull --ff-only
fi

echo "Rebuilding and restarting..."
docker compose up -d --build
SERVICE_STOPPED=0

if wait_healthy; then
    echo "Update complete."
    echo "Recovery point: $BACKUP_DIR"
else
    echo
    echo "Update failed. Roll back with:" >&2
    echo "  ./scripts/update.sh --rollback" >&2
    exit 1
fi
