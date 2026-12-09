#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# Move an installation from a git checkout (Webcam Manager 0.6 and older, installed with
# scripts/install.sh) to an installation folder that setup.sh manages. Run it once, inside
# the checkout, after the checkout is on release 0.7.0 or later:
#
#   git fetch --tags && git checkout v0.7.0      # if the checkout is still older
#   ./scripts/migrate-to-setup.sh [--yes]
#
# The folder keeps its path. Afterwards it contains only compose.yaml, .env, .env.example,
# setup.sh, data/ and backups/; the checkout itself is kept next to it as
# <folder>.git-checkout until you delete it. Steps:
#
#   1. pull the image of this release (nothing is stopped if that fails)
#   2. write the new .env: same secrets and settings, renamed keys, WCM_VERSION, and the
#      admin password as a hash instead of plain text
#   3. stop the old container and archive data/, certs/ and .env into
#      backups/pre-migration-<timestamp>.tar.gz
#   4. move data/ (and certs/ to data/certs/) into the new folder and swap the folders
#   5. start with compose.yaml and wait until the app is healthy; on failure everything is
#      put back and the old container is started again
set -eu

IMAGE_REPO="ghcr.io/reschcloud/webcam-manager"
OLD_CONTAINER="webcam-manager"   # container_name in docker-compose.yml up to 0.6
WAIT_SECONDS=600
YES=""

info() { printf '› %s\n' "$*"; }
warn() { printf '! %s\n' "$*" >&2; }
die()  { printf '\n✗ %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --yes|-y) YES=1 ;;
    -h|--help) sed -n '3,24s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "unknown argument: $arg (see --help)" ;;
  esac
done

CHECKOUT=$(cd "$(dirname "$0")/.." && pwd)
cd "$CHECKOUT"
NEW="$CHECKOUT.migrating"
OLD="$CHECKOUT.git-checkout"
STAMP=$(date +%Y%m%d-%H%M%S)
[ ! -e "$OLD" ] || OLD="$OLD-$STAMP"

# ---------------------------------------------------------------- checks
[ -d .git ] || die "$CHECKOUT is not a git checkout – nothing to migrate."
[ -f .env ] || die "$CHECKOUT has no .env – nothing to migrate. New installation: see README.md."
[ -d data ] || die "$CHECKOUT has no data/ folder."
if grep -Eq '^WCM_VERSION=[0-9]' .env; then die ".env already has WCM_VERSION – this folder was migrated."; fi
for f in compose.yaml .env.example setup.sh; do
  [ -f "$f" ] || die "$f is missing: the checkout is older than 0.7.0. Run: git fetch --tags && git checkout v0.7.0"
done
[ ! -e "$NEW" ] || die "$NEW exists (left over from an earlier attempt?) – remove it first."
[ -w "$(dirname "$CHECKOUT")" ] || die "No write access to $(dirname "$CHECKOUT") (needed to swap the folders)."
VERSION=$(sed -n 's/^__version__ = "\([0-9][0-9.]*\)"$/\1/p' app/__init__.py)
printf '%s' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || die "Cannot read the release version from app/__init__.py."
command -v tar >/dev/null 2>&1 || die "tar is missing."

DOCKER="docker"
command -v docker >/dev/null 2>&1 || die "docker is missing."
if ! docker info >/dev/null 2>&1; then
  command -v sudo >/dev/null 2>&1 || die "No access to Docker, and sudo is missing."
  info "sudo is needed for Docker."
  DOCKER="sudo docker"
fi
$DOCKER compose version >/dev/null 2>&1 || die "The Docker Compose plugin is missing."

as_owner() {  # run a command; if the files belong to the container user, again with sudo
  "$@" 2>/dev/null && return 0
  command -v sudo >/dev/null 2>&1 || { "$@"; return; }
  sudo "$@"
}

env_value() { sed -n "s/^$1=//p" "$2" | tail -n 1; }

printf '\nWebcam Manager: move %s to a setup.sh installation (release %s).\n' "$CHECKOUT" "$VERSION"
printf 'The app is stopped for the backup and the move (usually a few minutes).\n'
printf 'The checkout is kept as %s.\n\n' "$OLD"
if [ -z "$YES" ]; then
  printf 'Continue? [y/N] '
  read -r answer </dev/tty || answer=""
  case "$answer" in [yYjJ]*) ;; *) die "Cancelled – nothing changed." ;; esac
fi

# ---------------------------------------------------------------- 1. image
IMAGE="$IMAGE_REPO:$VERSION"
info "Pulling $IMAGE …"
$DOCKER pull "$IMAGE" >/dev/null || die "Could not pull $IMAGE – nothing changed."

# ---------------------------------------------------------------- 2. new folder and .env
umask 077
mkdir "$NEW"
cleanup_new() { rm -rf "$NEW"; }
trap cleanup_new EXIT
cp compose.yaml .env.example setup.sh "$NEW/"
chmod 644 "$NEW/compose.yaml" "$NEW/.env.example"
chmod 755 "$NEW/setup.sh"
mkdir "$NEW/backups"

# Renamed keys: WCM_PUBLISH_HOST/PORT → WCM_BIND/PORT (WCM_PORT used to be the port inside
# the container, now fixed to 8000), WCM_TLS_MODE → WCM_TLS, certificates under /data/certs.
# WCM_IMAGE/WCM_BUILD are replaced by WCM_VERSION.
awk -v version="$VERSION" '
  BEGIN { bind = ""; port = "" }
  /^WCM_(IMAGE|BUILD|PORT|KEEP_RECOVERY_POINTS)=/ { next }
  /^WCM_PUBLISH_HOST=/ { bind = substr($0, 18); next }
  /^WCM_PUBLISH_PORT=/ { port = substr($0, 18); next }
  /^WCM_TLS_MODE=/ { print "WCM_TLS=" substr($0, 14); next }
  /^WCM_SSL_(CERTFILE|KEYFILE)=\/certs\// { sub(/=\/certs\//, "=/data/certs/"); print; next }
  { print }
  END {
    print ""
    print "# Added by scripts/migrate-to-setup.sh"
    print "WCM_VERSION=" version
    print "WCM_BIND=" (bind != "" ? bind : "0.0.0.0")
    print "WCM_PORT=" (port != "" ? port : "8443")
  }' .env >"$NEW/.env"
# keys that are new in .env.example, with their defaults
for key in $(sed -n 's/^\([A-Z_][A-Z0-9_]*\)=.*/\1/p' .env.example); do
  grep -q "^$key=" "$NEW/.env" || grep "^$key=" .env.example | head -n 1 >>"$NEW/.env"
done

# The admin password: keep it, but store only its hash.
plain=$(env_value WCM_ADMIN_PASSWORD "$NEW/.env")
hash=$(env_value WCM_ADMIN_PASSWORD_HASH "$NEW/.env")
if [ -z "$hash" ] && [ -n "$plain" ]; then
  if hash=$(printf '%s\n' "$plain" | $DOCKER run --rm -i --network none --entrypoint python "$IMAGE" \
      -m app.cli hash-password --stdin) && [ "${hash#scrypt\$}" != "$hash" ]; then
    awk -v h="'$hash'" '
      /^WCM_ADMIN_PASSWORD_HASH=/ { print "WCM_ADMIN_PASSWORD_HASH=" h; next }
      /^WCM_ADMIN_PASSWORD=/ { print "WCM_ADMIN_PASSWORD="; next }
      { print }' "$NEW/.env" >"$NEW/.env.tmp" && mv "$NEW/.env.tmp" "$NEW/.env"
    info "The admin password stays the same; .env now keeps only its hash."
  else
    warn "Could not hash the admin password; it stays in .env as plain text."
  fi
fi
chmod 600 "$NEW/.env"

# ---------------------------------------------------------------- 3. stop and back up
OLD_RUNNING=""
if [ -n "$($DOCKER ps -q --filter "name=^/$OLD_CONTAINER\$")" ]; then
  OLD_RUNNING=1
  info "Stopping the old container …"
  $DOCKER stop "$OLD_CONTAINER" >/dev/null
fi
restart_old() { [ -z "$OLD_RUNNING" ] || $DOCKER start "$OLD_CONTAINER" >/dev/null 2>&1 || true; }
trap 'cleanup_new; restart_old' EXIT

ARCHIVE="$NEW/backups/pre-migration-$STAMP.tar.gz"
info "Backup of data/ and .env → backups/$(basename "$ARCHIVE") …"
paths="data .env"
[ ! -d certs ] || paths="$paths certs"
[ ! -d recovery ] || info "(recovery/ with the old update backups stays in the checkout)"
# shellcheck disable=SC2086  # paths is a list
as_owner tar czpf "$ARCHIVE" $paths || die "Backup failed – nothing changed, the old container runs again."
as_owner chown "$(id -u):$(id -g)" "$ARCHIVE" 2>/dev/null || true
chmod 600 "$ARCHIVE"

# ---------------------------------------------------------------- 4. move and swap
MOVED=""
revert() {
  warn "Putting everything back …"
  if [ -n "$MOVED" ]; then
    if [ -d "$OLD" ]; then  # the folders were (partly) swapped
      if [ -d "$CHECKOUT" ] && [ ! -e "$NEW" ]; then
        (cd "$CHECKOUT" && $DOCKER compose down >/dev/null 2>&1) || true
        mv "$CHECKOUT" "$NEW"
      fi
      [ -e "$CHECKOUT" ] || mv "$OLD" "$CHECKOUT"
    fi
    [ ! -d "$NEW/data/certs" ] || [ -e "$CHECKOUT/certs" ] || as_owner mv "$NEW/data/certs" "$CHECKOUT/certs" || true
    [ ! -d "$NEW/data" ] || [ -e "$CHECKOUT/data" ] || as_owner mv "$NEW/data" "$CHECKOUT/data" || true
    rm -rf "$NEW/compose.yaml" "$NEW/.env.example" "$NEW/setup.sh" "$NEW/.env"
    warn "The backup stays in $NEW/backups/."
  else
    cleanup_new
  fi
  restart_old
}
trap 'revert' EXIT

as_owner mv "$CHECKOUT/data" "$NEW/data"
MOVED=1
if [ -d "$CHECKOUT/certs" ] && [ ! -e "$NEW/data/certs" ]; then
  as_owner mv "$CHECKOUT/certs" "$NEW/data/certs"
fi
mv "$CHECKOUT" "$OLD"
mv "$NEW" "$CHECKOUT"
cd "$CHECKOUT"

# ---------------------------------------------------------------- 5. start
info "Starting Webcam Manager $VERSION …"
$DOCKER compose up -d
printf '› Waiting until the app is healthy '
waited=0; state=""
while [ "$waited" -lt "$WAIT_SECONDS" ]; do
  id=$($DOCKER compose ps -q app 2>/dev/null | head -n 1)
  state=$($DOCKER inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || echo missing)
  case "$state" in
    healthy) break ;;
    exited|dead) break ;;
  esac
  printf '.'; sleep 5; waited=$((waited + 5))
done
if [ "$state" != healthy ]; then
  printf ' failed (%s).\n\n' "$state"
  $DOCKER compose logs --tail 40 app >&2 || true
  die "Webcam Manager $VERSION did not become healthy."
fi
printf ' ready.\n'

trap - EXIT
[ -z "$($DOCKER ps -aq --filter "name=^/$OLD_CONTAINER\$")" ] || $DOCKER rm "$OLD_CONTAINER" >/dev/null || true

printf '\n✓ Migrated. Webcam Manager %s runs from %s.\n' "$VERSION" "$CHECKOUT"
printf '  Updates from now on, in that folder:  ./setup.sh update\n'
printf '  Your shell is still in the old folder – run:  cd %s\n' "$CHECKOUT"
printf '  The old checkout is in %s; delete it once everything works.\n' "$OLD"
printf '  Backup from before the move: %s\n' "$CHECKOUT/backups/$(basename "$ARCHIVE")"
