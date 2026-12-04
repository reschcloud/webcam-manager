#!/usr/bin/env bash
# Install or update Webcam Manager from a git checkout.
# Install and update deliberately share one entry point so both paths use the
# same preflight checks, backup/rollback logic and health verification.
set -euo pipefail

umask 077

# Run from a temporary copy. Updating or rolling back can check out another
# release, which replaces this script on disk while bash is still reading it.
if [ -z "${WCM_INSTALLER_COPY:-}" ]; then
    installer_copy="$(mktemp "${TMPDIR:-/tmp}/wcm-install.XXXXXX")"
    cp "${BASH_SOURCE[0]}" "$installer_copy"
    chmod 700 "$installer_copy"
    WCM_INSTALLER_SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    export WCM_INSTALLER_COPY="$installer_copy"
    export WCM_INSTALLER_SOURCE_DIR
    exec bash "$installer_copy" "$@"
fi
cleanup_installer_copy() {
    [ -z "${WCM_INSTALLER_COPY:-}" ] || rm -f "$WCM_INSTALLER_COPY"
}
trap cleanup_installer_copy EXIT

SCRIPT_DIR="${WCM_INSTALLER_SOURCE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

MODE=""
REF=""
TARGET_ARG=""
REPO_URL="${WCM_REPO_URL:-}"
DEFAULT_INSTALL_DIR="${WCM_INSTALL_DIR:-$HOME/webcam-manager}"
ALLOW_DIRTY=0
BUILD=0
OFFLINE=0
FORCE=0
SERVICE_STOPPED=0
IMAGE_REPO="${WCM_IMAGE_REPO:-ghcr.io/reschcloud/webcam-manager}"
LOCAL_IMAGE="webcam-manager:local"
KEEP_RECOVERY="${WCM_KEEP_RECOVERY_POINTS:-3}"

usage() {
    cat <<'EOF'
Webcam Manager installer and updater.

Usage:
  ./scripts/install.sh [options]

Without an action flag the mode is detected automatically: an existing
installation (a checkout with .env) is updated, otherwise it is installed.

Actions:
  --install            Install: create .env and certificate, pull and start
  --update             Update: latest release tag, data backup, pull, health check
  --rollback           Restore the previous commit, image, database, payloads and .env
  -h, --help           Show this help and exit

Options:
  --ref REF            Tag or branch to install/update (default: latest v* tag)
  --dir DIR            Target checkout (default: this checkout or $WCM_INSTALL_DIR)
  --repo-url URL       Clone URL when the target does not exist
  --build              Build the image locally instead of pulling from GHCR
  --allow-dirty        Allow --update with local changes in the worktree
  --offline            Do not fetch tags; use the release tags already in the checkout
  --force              Reinstall even if the target version is already installed
  --                   End of options

Environment:
  WCM_REPO_URL         Default clone URL when not running from a checkout
  WCM_INSTALL_DIR      Clone destination when not running from a checkout
  WCM_IMAGE_REPO       Container image repository
                       (default: ghcr.io/reschcloud/webcam-manager)
  WCM_TZ               Proposed timezone for a new .env
  WCM_CERT_HOST        Certificate hostname for a new .env (default: localhost)
  WCM_PUBLISH_PORT     Port printed after install (default: 8443)
  WCM_KEEP_RECOVERY_POINTS
                       Recovery points kept after a successful update (default: 3);
                       older ones and their images are removed

Examples:
  ./scripts/install.sh                    # install, or update if already installed
  ./scripts/install.sh --update           # force an update to the latest release
  ./scripts/install.sh --ref v0.1.6       # install/update a specific release tag
  ./scripts/install.sh --build            # build the selected release locally
  ./scripts/install.sh --rollback         # undo the last update
  ./scripts/install.sh --help
EOF
}

die() { echo "error: $*" >&2; exit 1; }
info() { echo "$*"; }
warn() { echo "warning: $*" >&2; }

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
        --build) BUILD=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --offline) OFFLINE=1; shift ;;
        --force) FORCE=1; shift ;;
        --) shift; break ;;
        -*)
            die "unknown option: $1 (try --help)" ;;
        *)
            [ -z "$TARGET_ARG" ] || die "unexpected argument: $1 (try --help)"
            TARGET_ARG="$1"; shift ;;
    esac
done

[ $# -eq 0 ] || die "unexpected argument: $1 (try --help)"
[[ "$KEEP_RECOVERY" =~ ^[1-9][0-9]*$ ]] || die "WCM_KEEP_RECOVERY_POINTS must be a positive number"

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

env_value() {
    grep -m1 "^$1=" .env 2>/dev/null | cut -d= -f2- || true
}

env_uses_build() {
    [ "$(env_value WCM_BUILD)" = "1" ]
}

compose() {
    if env_uses_build && [ -f docker-compose.build.yml ]; then
        docker compose -f docker-compose.yml -f docker-compose.build.yml "$@"
    else
        docker compose "$@"
    fi
}

# Recovery points live next to .env, outside the container-writable data/
# volume: a compromised container must not be able to plant a "backup" that a
# later --rollback executes or extracts on the host.
RECOVERY_DIR="recovery"

valid_image() {
    [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9./:_@-]*$ ]]
}

valid_build() {
    [[ "$1" =~ ^[01]$ ]]
}

# Rewrite KEY=value in .env without passing the value through sed, so it can
# never be interpreted as a sed command (GNU sed's "e" flag runs shell code).
set_env_value() {
    local key="$1" value="$2" tmp
    tmp="$(mktemp .env.XXXXXX)"
    if [ -f .env ]; then
        KEY="$key" VALUE="$value" awk '
            BEGIN { key = ENVIRON["KEY"]; value = ENVIRON["VALUE"]; done = 0 }
            index($0, key "=") == 1 { if (!done) { print key "=" value; done = 1 } ; next }
            { print }
            END { if (!done) print key "=" value }
        ' .env > "$tmp"
    else
        printf '%s=%s\n' "$key" "$value" > "$tmp"
    fi
    chmod 600 "$tmp"
    mv -f "$tmp" .env
}

set_image_env() {
    local image="$1" build="$2"
    valid_image "$image" || die "refusing invalid image name: $image"
    valid_build "$build" || die "refusing invalid build flag: $build"
    set_env_value WCM_IMAGE "$image"
    set_env_value WCM_BUILD "$build"
}

version_from_checkout() {
    sed -n 's/^__version__ = "\([^"]*\)"/\1/p' app/__init__.py 2>/dev/null | head -n 1
}

latest_release_tag() {
    git tag --list 'v[0-9]*' --sort=-v:refname | head -n 1
}

target_image() {
    if [ "$BUILD" -eq 1 ]; then
        printf '%s' "$LOCAL_IMAGE"
        return
    fi
    local version
    version="$(version_from_checkout)"
    [ -n "$version" ] || die "cannot determine the version from app/__init__.py"
    printf '%s:%s' "$IMAGE_REPO" "$version"
}

fetch_image() {
    local image="$1" build="$2"
    if [ "$build" -eq 1 ]; then
        info "Building $image from the current checkout..."
        if [ -f docker-compose.build.yml ]; then
            docker compose -f docker-compose.yml -f docker-compose.build.yml build webcam-manager
        else
            # Release checkouts before the build override existed.
            docker build -t "$image" .
        fi
    else
        info "Pulling $image..."
        docker pull "$image" || die \
            "could not pull $image; check network access and GHCR access (docker login ghcr.io)"
    fi
}

start_container() {
    compose up -d --no-build
}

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
    compose ps --status running --quiet webcam-manager 2>/dev/null | grep -q .
}

stop_service() {
    compose stop webcam-manager >/dev/null 2>&1 || return 1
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
    compose logs --tail=100 webcam-manager >&2 || true
    return 1
}

restart_on_error() {
    local rc=$?
    if [ "$SERVICE_STOPPED" -eq 1 ]; then
        echo "restarting the previous container after an error" >&2
        compose up -d --no-build >/dev/null 2>&1 || true
    fi
    cleanup_installer_copy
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

checkout_target() {
    local ref="$REF"
    require_git
    if [ "$OFFLINE" -eq 1 ]; then
        info "Offline: using the release tags already in this checkout."
    else
        info "Fetching release tags..."
        local fetch_log
        # Never continue silently with stale tags: that reinstalls the current
        # version and looks like a successful update.
        if ! fetch_log="$(git fetch --tags --force 2>&1)"; then
            printf '%s\n' "$fetch_log" | sed 's/^/  git: /' >&2
            die "could not fetch release tags from $(git remote get-url origin 2>/dev/null || echo origin).
Check network access and repository credentials (for SSH remotes: key and ssh-agent of
the user running this script), or rerun with --offline to use the local tags."
        fi
    fi

    if [ -z "$ref" ]; then
        ref="$(latest_release_tag)"
        if [ -z "$ref" ]; then
            if [ "$BUILD" -eq 1 ]; then
                info "No release tag found; building the current checkout."
                return 0
            fi
            die "no release tag found; pass --ref or use --build"
        fi
    fi

    case "$ref" in
        v[0-9]*.[0-9]*.[0-9]*) ;;
        *)
            [ "$BUILD" -eq 1 ] || die \
                "container images are published for release tags only; use --build for $ref"
            ;;
    esac

    info "Checking out $ref..."
    if ! git checkout --detach "$ref" 2>/dev/null; then
        git checkout --detach "origin/$ref"
    fi
}

run_install() {
    checkout_target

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

    local image
    image="$(target_image)"
    fetch_image "$image" "$BUILD"
    set_image_env "$image" "$BUILD"

    info "Starting the container..."
    start_container

    local status="unknown"
    for _ in $(seq 1 60); do
        status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' webcam-manager 2>/dev/null || true)"
        [ "$status" = "healthy" ] && break
        sleep 2
    done

    local port="${WCM_PUBLISH_PORT:-8443}"
    if [ "$status" != "healthy" ]; then
        echo "Container did not become healthy (status: $status)." >&2
        compose logs --tail=80 webcam-manager >&2 || true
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
    if [ -d "$backup_dir/payloads" ] && [ ! -L "$backup_dir/payloads" ]; then
        rm -rf -- data/snapshots
        mkdir -p data/snapshots
        cp -a "$backup_dir/payloads/." data/snapshots/
        info "Payloads restored from $backup_dir/payloads"
    fi
}

find_recovery_point() {
    local base
    for base in "$RECOVERY_DIR" data/backups; do
        [ -d "$base" ] && [ ! -L "$base" ] || continue
        find "$base" -maxdepth 1 -mindepth 1 -type d -name 'update-*' ! -name '*.rolled-back' \
            | sort \
            | while read -r dir; do
                [ -f "$dir/commit.txt" ] && [ ! -L "$dir/commit.txt" ] || continue
                if [ -f "$dir/data.tar.gz" ] || [ -f "$dir/pre-update.sqlite3" ] \
                    || [ -d "$dir/payloads" ]; then
                    printf '%s\n' "$dir"
                fi
            done \
            | tail -n 1 \
            | grep . && return 0
    done
    return 1
}

read_line() {
    # First line of a small regular file (never follow symlinks).
    local file="$1"
    [ -f "$file" ] && [ ! -L "$file" ] || return 0
    head -c 512 "$file" | head -n 1 | tr -d '\r'
}

run_rollback() {
    require_git
    command -v tar >/dev/null 2>&1 || die "tar is required for --rollback"

    BACKUP_DIR="$(find_recovery_point || true)"
    [ -n "$BACKUP_DIR" ] || die "no usable update backup found under $RECOVERY_DIR/ or data/backups/"
    [ ! -L "$BACKUP_DIR" ] || die "$BACKUP_DIR is a symlink; refusing to use it"
    local legacy=0
    case "$BACKUP_DIR" in
        data/*)
            legacy=1
            warn "Using a recovery point from data/backups (written before recovery/ existed)."
            warn "Its contents are validated strictly and its .env copy is not restored."
            ;;
    esac

    TARGET_COMMIT="$(read_line "$BACKUP_DIR/commit.txt")"
    [[ "$TARGET_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "$BACKUP_DIR/commit.txt is not a commit hash"
    git rev-parse --verify --quiet "${TARGET_COMMIT}^{commit}" >/dev/null \
        || die "commit $TARGET_COMMIT from $BACKUP_DIR does not exist in this checkout"
    info "Rolling back to $TARGET_COMMIT (backup: $BACKUP_DIR)"

    local image build_status
    image="$(read_line "$BACKUP_DIR/image.txt")"
    if [ -z "$image" ] && [ "$legacy" -eq 0 ] && [ -f "$BACKUP_DIR/env" ]; then
        image="$(grep -m1 '^WCM_IMAGE=' "$BACKUP_DIR/env" 2>/dev/null | cut -d= -f2- || true)"
    fi
    build_status="$(read_line "$BACKUP_DIR/build.txt")"
    [ -z "$image" ] || valid_image "$image" || die "$BACKUP_DIR names an invalid image"
    [ -z "$build_status" ] || valid_build "$build_status" \
        || die "$BACKUP_DIR has an invalid build flag"

    git checkout --detach "$TARGET_COMMIT"

    if [ -z "$image" ]; then
        local version
        version="$(version_from_checkout)"
        [ -n "$version" ] || die "cannot determine the previous image version"
        image="$IMAGE_REPO:$version"
    fi
    if [ -z "$build_status" ]; then
        if [ "$image" = "$LOCAL_IMAGE" ]; then
            build_status=1
        else
            build_status=0
        fi
    fi

    # Fetch/build the previous image before stopping the running service, so a
    # missing registry image or failed build leaves the installation untouched.
    fetch_image "$image" "$build_status"

    local restore_dir=""
    if [ -f "$BACKUP_DIR/data.tar.gz" ]; then
        # Extract into a fresh directory first: tar must never write through a
        # symlink that something placed in data/ beforehand.
        restore_dir="$(mktemp -d .data-restore.XXXXXX)"
        tar -xzf "$BACKUP_DIR/data.tar.gz" -C "$restore_dir" --no-same-owner \
            || die "could not extract $BACKUP_DIR/data.tar.gz"
    fi

    stop_service || die "could not stop the container; refusing to replace the database"
    SERVICE_STOPPED=1

    if [ -n "$restore_dir" ]; then
        mkdir -p data
        find data -mindepth 1 -maxdepth 1 ! -name backups -exec rm -rf -- {} +
        cp -a "$restore_dir/." data/
        rm -rf -- "$restore_dir"
        info "Data directory restored from $BACKUP_DIR/data.tar.gz"
    else
        # Backups created before the full-data archive are still usable.
        if [ -f "$BACKUP_DIR/pre-update.sqlite3" ] && [ ! -L "$BACKUP_DIR/pre-update.sqlite3" ]; then
            rm -f data/webcam-manager.sqlite3 data/webcam-manager.sqlite3-wal data/webcam-manager.sqlite3-shm
            cp "$BACKUP_DIR/pre-update.sqlite3" data/webcam-manager.sqlite3
            info "Database restored from $BACKUP_DIR/pre-update.sqlite3"
        fi
        restore_payloads_compat "$BACKUP_DIR"
    fi

    if [ "$legacy" -eq 0 ] && [ -f "$BACKUP_DIR/env" ] && [ ! -L "$BACKUP_DIR/env" ]; then
        cp "$BACKUP_DIR/env" .env
        chmod 600 .env
    fi
    set_image_env "$image" "$build_status"

    info "Starting the restored container..."
    start_container
    SERVICE_STOPPED=0
    if wait_healthy; then
        mv "$BACKUP_DIR" "${BACKUP_DIR}.rolled-back"
        info "Rollback complete."
    else
        die "rollback container is not healthy"
    fi
}

# Every update archives all of data/ (database and payloads), so recovery points
# must not pile up. Keep the newest few for --rollback; rolled-back ones are no
# longer used by --rollback at all.
prune_recovery_points() {
    [ -d "$RECOVERY_DIR" ] && [ ! -L "$RECOVERY_DIR" ] || return 0
    local dir points=() count i
    while IFS= read -r dir; do
        info "Removing rolled-back recovery point $dir"
        rm -rf -- "$dir"
    done < <(find "$RECOVERY_DIR" -maxdepth 1 -mindepth 1 -type d -name 'update-*.rolled-back')
    while IFS= read -r dir; do
        points+=("$dir")
    done < <(find "$RECOVERY_DIR" -maxdepth 1 -mindepth 1 -type d -name 'update-*' \
        ! -name '*.rolled-back' | sort)
    count=${#points[@]}
    for ((i = 0; i < count - KEEP_RECOVERY; i++)); do
        info "Removing old recovery point ${points[i]}"
        rm -rf -- "${points[i]}"
    done
}

# Remove release images that neither the running installation nor a remaining
# recovery point refers to. Images of other repositories are never touched.
prune_old_images() {
    local keep=() image dir ref wanted
    keep+=("$(env_value WCM_IMAGE)")
    if [ -d "$RECOVERY_DIR" ] && [ ! -L "$RECOVERY_DIR" ]; then
        for dir in "$RECOVERY_DIR"/update-*; do
            [ -d "$dir" ] || continue
            case "$dir" in *.rolled-back) continue ;; esac
            image="$(read_line "$dir/image.txt")"
            [ -z "$image" ] || keep+=("$image")
        done
    fi
    while IFS= read -r ref; do
        case "$ref" in *"<none>"*) continue ;; esac
        wanted=0
        for image in "${keep[@]}"; do
            [ "$ref" = "$image" ] && wanted=1 && break
        done
        [ "$wanted" -eq 1 ] && continue
        if docker image rm "$ref" >/dev/null 2>&1; then
            info "Removed old image $ref"
        fi
    done < <(docker image ls "$IMAGE_REPO" --format '{{.Repository}}:{{.Tag}}' 2>/dev/null || true)
}

run_update() {
    require_git
    command -v tar >/dev/null 2>&1 || die "tar is required for --update"

    if [ "$ALLOW_DIRTY" -eq 0 ] && [ -n "$(git status --porcelain)" ]; then
        die "working tree is dirty; commit/stash changes or pass --allow-dirty"
    fi
    [ -d data ] || die "data/ directory is missing; refusing to update without a recovery point"

    local stamp backup_dir prev_commit prev_version current_image current_build image version
    prev_commit="$(git rev-parse HEAD)"
    prev_version="$(version_from_checkout)"
    current_image="$(env_value WCM_IMAGE)"
    current_build="$(env_value WCM_BUILD)"
    [ -n "$current_build" ] || current_build=0
    if [ -z "$current_image" ]; then
        version="$(version_from_checkout)"
        [ -n "$version" ] || die "cannot determine the current image version"
        current_image="$IMAGE_REPO:$version"
    fi
    info "Previous commit: $prev_commit"
    info "Previous image: $current_image"

    checkout_target
    version="$(version_from_checkout)"
    image="$(target_image)"
    info "Installed: ${prev_version:-unknown} -> target: ${version:-unknown}"

    if [ "$FORCE" -eq 0 ] && [ "$(git rev-parse HEAD)" = "$prev_commit" ] \
        && [ "$image" = "$current_image" ] && [ "$BUILD" = "$current_build" ]; then
        info "Already up to date (${version}). Nothing to do; use --force to reinstall."
        exit 0
    fi
    if [ -z "$REF" ] && [ "$FORCE" -eq 0 ] && [ -n "$prev_version" ] && [ -n "$version" ] \
        && [ "$prev_version" != "$version" ] \
        && [ "$(printf '%s\n%s\n' "$prev_version" "$version" | sort -V | tail -n 1)" = "$prev_version" ]; then
        git checkout --quiet --detach "$prev_commit"
        die "the newest release tag ($version) is older than the installed version ($prev_version).
Refusing to downgrade; pass --ref to choose a version explicitly."
    fi
    fetch_image "$image" "$BUILD"

    # Create the recovery point only after the target image is available, so a
    # failed pull/build does not leave a half-written backup for --rollback.
    stamp="$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$RECOVERY_DIR"
    chmod 700 "$RECOVERY_DIR"
    backup_dir="$RECOVERY_DIR/update-${stamp}"
    mkdir -p "$backup_dir"
    chmod 700 "$backup_dir"
    printf '%s\n' "$prev_commit" > "$backup_dir/commit.txt"
    printf '%s\n' "$current_image" > "$backup_dir/image.txt"
    printf '%s\n' "$current_build" > "$backup_dir/build.txt"
    if [ -f .env ]; then
        cp .env "$backup_dir/env"
        chmod 600 "$backup_dir/env"
    fi
    info "Backup directory: $backup_dir"

    # Stop workers before taking the recovery point so no transfer can delete a
    # payload between the DB backup and the restart.
    if running; then
        stop_service || die "could not stop the container before backup"
        SERVICE_STOPPED=1
    fi

    info "Archiving data/ (database and payloads)..."
    tar --exclude='./backups' -czf "$backup_dir/data.tar.gz" -C data .
    [ -s "$backup_dir/data.tar.gz" ] || die "data archive is empty; refusing to update"

    set_image_env "$image" "$BUILD"

    info "Starting the updated container..."
    start_container
    SERVICE_STOPPED=0

    if wait_healthy; then
        info "Update complete."
        info "Recovery point: $backup_dir"
        prune_recovery_points
        prune_old_images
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
