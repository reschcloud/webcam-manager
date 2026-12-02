#!/usr/bin/env bash
# Install or update Webcam Manager from a git checkout.
# Install and update deliberately share one entry point so both paths use the
# same preflight checks, backup/rollback logic and health verification.
set -euo pipefail

umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

MODE=""
REF=""
TARGET_ARG=""
REPO_URL="${WCM_REPO_URL:-}"
DEFAULT_INSTALL_DIR="${WCM_INSTALL_DIR:-$HOME/webcam-manager}"
ALLOW_DIRTY=0
SERVICE_STOPPED=0

usage() {
    cat <<'EOF'
Webcam Manager installer and updater.

Usage:
  ./scripts/install.sh [options]

Without an action flag the mode is detected automatically: an existing
installation (a checkout with .env) is updated, otherwise it is installed.

Actions:
  --install            Install: create .env and certificate, build and start
  --update             Update: latest release tag, data backup, rebuild, health check
  --rollback           Restore the previous commit, database, payloads and .env
  -h, --help           Show this help and exit

Options:
  --ref REF            Tag or branch to install/update (default: latest v* tag)
  --dir DIR            Target checkout (default: this checkout or $WCM_INSTALL_DIR)
  --repo-url URL       Clone URL when the target does not exist
  --allow-dirty        Allow --update with local changes in the worktree
  --                   End of options

Environment:
  WCM_REPO_URL         Default clone URL when not running from a checkout
  WCM_INSTALL_DIR      Clone destination when not running from a checkout
  WCM_TZ               Proposed timezone for a new .env
  WCM_CERT_HOST        Certificate hostname for a new .env (default: localhost)
  WCM_PUBLISH_PORT     Port printed after install (default: 8443)

Examples:
  ./scripts/install.sh                    # install, or update if already installed
  ./scripts/install.sh --update           # force an update to the latest release
  ./scripts/install.sh --ref v0.1.5       # install/update a specific tag or branch
  ./scripts/install.sh --rollback         # undo the last update
  ./scripts/install.sh --help
EOF
}

die() { echo "error: $*" >&2; exit 1; }
info() { echo "$*"; }

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --install) MODE=install; shift ;;
        --update) MODE=update; shift ;;
        --rollback) MODE=rollback; shift ;;
        --ref)
            [ $# -ge 2 ] && [ -n "$2" ] || die "--ref requires a value (try --help)"
            REF="$2"; shift 2 ;;
        --ref=*)
            REF="${1#*=}"; [ -n "$REF" ] || die "--ref requires a value (try --help)"; shift ;;
        --dir)
            [ $# -ge 2 ] && [ -n "$2" ] || die "--dir requires a value (try --help)"
            TARGET_ARG="$2"; shift 2 ;;
        --dir=*)
            TARGET_ARG="${1#*=}"; [ -n "$TARGET_ARG" ] || die "--dir requires a value (try --help)"; shift ;;
        --repo-url)
            [ $# -ge 2 ] && [ -n "$2" ] || die "--repo-url requires a value (try --help)"
            REPO_URL="$2"; shift 2 ;;
        --repo-url=*)
            REPO_URL="${1#*=}"; [ -n "$REPO_URL" ] || die "--repo-url requires a value (try --help)"; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --) shift; break ;;
        -*)
            die "unknown option: $1 (try --help)" ;;
        *)
            [ -z "$TARGET_ARG" ] || die "unexpected argument: $1 (try --help)"
            TARGET_ARG="$1"; shift ;;
    esac
done

[ $# -eq 0 ] || die "unexpected argument: $1 (try --help)"

command -v docker >/dev/null 2>&1 || die "docker is required"
docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"

resolve_target() {
    local target="$TARGET_ARG"

    if [ -z "$target" ]; then
        if [ -f "$SOURCE_DIR/docker-compose.yml" ] && [ -f "$SOURCE_DIR/.env.example" ]; then
            target="$SOURCE_DIR"
        elif [ -n "$REPO_URL" ]; then
            target="$DEFAULT_INSTALL_DIR"
        else
            die "run from a checkout, pass --dir DIR, or set --repo-url/WCM_REPO_URL"
        fi
    fi

    if [ ! -e "$target" ]; then
        [ -n "$REPO_URL" ] || die "$target does not exist; pass --repo-url or set WCM_REPO_URL"
        command -v git >/dev/null 2>&1 || die "git is required to clone $REPO_URL"
        echo "Cloning $REPO_URL into $target" >&2
        mkdir -p "$(dirname "$target")"
        git clone "$REPO_URL" "$target"
    fi

    [ -d "$target" ] || die "$target is not a directory"
    target="$(cd "$target" && pwd)"
    [ -f "$target/docker-compose.yml" ] || \
        die "$target is not a webcam-manager checkout (docker-compose.yml missing)"
    printf '%s\n' "$target"
}

TARGET="$(resolve_target)"
cd "$TARGET"

if [ -z "$MODE" ]; then
    if [ -f .env ]; then
        MODE=update
        info "Existing installation detected: updating."
    else
        MODE=install
    fi
fi

is_git_repo() {
    git rev-parse --is-inside-work-tree >/dev/null 2>&1
}

require_git() {
    command -v git >/dev/null 2>&1 || die "git is required for $MODE"
    is_git_repo || die "$TARGET is not a git checkout; $MODE needs git"
}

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

restart_on_error() {
    local rc=$?
    if [ "$SERVICE_STOPPED" -eq 1 ]; then
        echo "restarting the previous container after an error" >&2
        docker compose up -d >/dev/null 2>&1 || true
    fi
    return "$rc"
}
trap restart_on_error EXIT

detect_timezone() {
    local tz="${WCM_TZ:-}"
    if [ -z "$tz" ]; then
        if [ -f /etc/timezone ]; then
            tz="$(cat /etc/timezone)"
        else
            tz="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)"
        fi
    fi
    printf '%s\n' "$tz"
}

checkout_ref_install() {
    [ -n "$REF" ] || return 0
    require_git
    info "Fetching $REF..."
    git fetch --tags --force
    if ! git checkout --detach "$REF" 2>/dev/null; then
        git checkout --detach "origin/$REF"
    fi
}

run_install() {
    checkout_ref_install

    local new_password=""
    if [ ! -f .env ]; then
        [ -f .env.example ] || die "$TARGET is missing .env.example"
        cp .env.example .env
        local secret tz host
        secret="$(openssl rand -hex 32)"
        new_password="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 20)"
        tz="$(detect_timezone)"
        host="${WCM_CERT_HOST:-localhost}"
        sed -i "s|^WCM_SECRET_KEY=.*|WCM_SECRET_KEY=${secret}|" .env
        sed -i "s|^WCM_ADMIN_PASSWORD=.*|WCM_ADMIN_PASSWORD=${new_password}|" .env
        sed -i "s|^WCM_TZ=.*|WCM_TZ=${tz}|" .env
        sed -i "s|^WCM_CERT_HOST=.*|WCM_CERT_HOST=${host}|" .env
        chmod 600 .env
        info "Created .env with random secrets."
    else
        chmod 600 .env
        info "Keeping existing .env."
    fi

    mkdir -p data certs
    chmod 700 data certs
    if [ ! -s certs/server.crt ] || [ ! -s certs/server.key ]; then
        "$TARGET/scripts/gen-certs.sh" certs "${WCM_CERT_HOST:-localhost}"
    fi

    info "Building and starting the container..."
    docker compose up -d --build

    local status="unknown"
    for _ in $(seq 1 60); do
        status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' webcam-manager 2>/dev/null || true)"
        [ "$status" = "healthy" ] && break
        sleep 2
    done

    local port="${WCM_PUBLISH_PORT:-8443}"
    if [ "$status" != "healthy" ]; then
        echo "Container did not become healthy (status: $status)." >&2
        docker compose logs --tail=80 webcam-manager >&2 || true
        exit 1
    fi

    echo
    echo "Webcam Manager is running: https://localhost:${port}/"
    local admin_user
    admin_user="$(grep '^WCM_ADMIN_USER=' .env 2>/dev/null | cut -d= -f2- || true)"
    echo "Admin user: ${admin_user:-admin}"
    if [ -n "$new_password" ]; then
        echo "Admin password: stored in .env (WCM_ADMIN_PASSWORD, mode 0600)."
        echo "Read it with: grep '^WCM_ADMIN_PASSWORD=' .env"
    else
        echo "Admin password: see WCM_ADMIN_PASSWORD in .env"
    fi
    echo "Self-signed certificate: the browser will warn until you trust it or use a reverse proxy."
}

restore_payloads_compat() {
    local backup_dir="$1"
    if [ -d "$backup_dir/payloads" ]; then
        mkdir -p data/snapshots
        cp -a "$backup_dir/payloads/." data/snapshots/
        info "Payloads restored from $backup_dir/payloads"
    fi
}

run_rollback() {
    require_git
    command -v tar >/dev/null 2>&1 || die "tar is required for --rollback"

    mkdir -p data/backups
    BACKUP_DIR="$(find data/backups -maxdepth 1 -type d -name 'update-*' ! -name '*.rolled-back' | sort | tail -n 1)"
    [ -n "$BACKUP_DIR" ] || die "no update backup found under data/backups"
    [ -f "$BACKUP_DIR/commit.txt" ] || die "$BACKUP_DIR has no commit.txt"
    TARGET_COMMIT="$(cat "$BACKUP_DIR/commit.txt")"
    info "Rolling back to $TARGET_COMMIT (backup: $BACKUP_DIR)"

    stop_service || die "could not stop the container; refusing to replace the database"
    SERVICE_STOPPED=1

    git checkout --detach "$TARGET_COMMIT"

    if [ -f "$BACKUP_DIR/data.tar.gz" ]; then
        mkdir -p data
        rm -rf data/snapshots data/fallback
        rm -f data/webcam-manager.sqlite3 data/webcam-manager.sqlite3-wal data/webcam-manager.sqlite3-shm
        tar -xzf "$BACKUP_DIR/data.tar.gz" -C data
        info "Data directory restored from $BACKUP_DIR/data.tar.gz"
    else
        # Backups created before the full-data archive are still usable.
        if [ -f "$BACKUP_DIR/pre-update.sqlite3" ]; then
            cp "$BACKUP_DIR/pre-update.sqlite3" data/webcam-manager.sqlite3
            rm -f data/webcam-manager.sqlite3-wal data/webcam-manager.sqlite3-shm
            info "Database restored from $BACKUP_DIR/pre-update.sqlite3"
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
        info "Rollback complete."
    else
        die "rollback container is not healthy"
    fi
}

run_update() {
    require_git
    command -v tar >/dev/null 2>&1 || die "tar is required for --update"

    if [ "$ALLOW_DIRTY" -eq 0 ] && [ -n "$(git status --porcelain)" ]; then
        die "working tree is dirty; commit/stash changes or pass --allow-dirty"
    fi

    local stamp backup_dir prev_commit ref
    stamp="$(date +%Y%m%d-%H%M%S)"
    backup_dir="data/backups/update-${stamp}"
    mkdir -p "$backup_dir"
    chmod 700 "$backup_dir"
    prev_commit="$(git rev-parse HEAD)"
    printf '%s\n' "$prev_commit" > "$backup_dir/commit.txt"
    if [ -f .env ]; then
        cp .env "$backup_dir/env"
        chmod 600 "$backup_dir/env"
    fi
    info "Previous commit: $prev_commit"
    info "Backup directory: $backup_dir"

    # Stop workers before taking the recovery point so no transfer can delete a
    # payload between the DB backup and the restart.
    if running; then
        stop_service || die "could not stop the container before backup"
        SERVICE_STOPPED=1
    fi

    if [ -d data ]; then
        info "Archiving data/ (database and payloads)..."
        tar --exclude='./backups' -czf "$backup_dir/data.tar.gz" -C data .
    else
        die "data/ directory is missing; refusing to update without a recovery point"
    fi
    [ -s "$backup_dir/data.tar.gz" ] || die "data archive is empty; refusing to update"

    info "Fetching updates..."
    git fetch --tags --force

    ref="$REF"
    if [ -z "$ref" ]; then
        ref="$(git tag --list 'v*' --sort=-v:refname | head -n 1 || true)"
    fi

    if [ -n "$ref" ]; then
        info "Checking out $ref"
        if ! git checkout --detach "$ref" 2>/dev/null; then
            git checkout --detach "origin/$ref"
        fi
    else
        info "No release tag found; pulling the current branch"
        git pull --ff-only
    fi

    info "Rebuilding and restarting..."
    docker compose up -d --build
    SERVICE_STOPPED=0

    if wait_healthy; then
        info "Update complete."
        info "Recovery point: $backup_dir"
    else
        echo
        echo "Update failed. Roll back with:" >&2
        echo "  $TARGET/scripts/install.sh --rollback" >&2
        exit 1
    fi
}

case "$MODE" in
    install) run_install ;;
    update) run_update ;;
    rollback) run_rollback ;;
    *) die "unknown mode: $MODE (try --help)" ;;
esac
