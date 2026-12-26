#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# Webcam Manager – install, update, roll back, check and back up. One script for everything:
#
#   curl -fsSL https://raw.githubusercontent.com/reschcloud/webcam-manager/main/setup.sh | sh
#
#   ./setup.sh                 not installed: install; installed: offer an update
#   ./setup.sh install         install the latest release (WCM_VERSION=X.Y.Z to choose one)
#   ./setup.sh update [X.Y.Z]  update to the latest or a given release
#   ./setup.sh rollback        previous version with the data from before the last update
#   ./setup.sh status          containers, health, installed and latest version
#   ./setup.sh backup          backup of the data, .env and the compose files into backups/
#   ./setup.sh help
#   --yes                      answer every question with its default (cron, automation)
#   --no-start                 install: create .env and folders, but do not start yet
#
# Implements the reschcloud setup contract (project-template STANDARD.md, section 3):
# no git on the server, the version is pinned in .env, the files of each release are loaded
# from raw.githubusercontent.com/<repo>/vX.Y.Z/, and an update shows the upgrade notes, makes
# a backup, merges new .env keys, renews this script and waits until the app is healthy.
set -eu
# shellcheck disable=SC2034  # read by renew_self from the downloaded file
SETUP_CONTRACT=1  # renew_self only accepts scripts that carry this line

# ================================================================ app configuration
APP_NAME="Webcam Manager"
APP_SLUG="webcam-manager"
PREFIX="WCM"
DEFAULT_PORT="8443"
REPO="reschcloud/$APP_SLUG"
SERVICE="app"            # compose service of the app (healthcheck required)
DATA_DIRS="data"         # everything persistent; part of every backup
KEEP_BACKUPS=3           # automatic pre-update backups to keep (each holds all images)
WAIT_SECONDS=600         # how long to wait for "healthy" (migrations can be slow)
FALLBACK_VERSION="0.11.0"      # only if GitHub cannot be asked (rate limit); scripts/release.sh keeps it current

PASSWORD_CHOSEN=""       # set by hook_configure_env, read by hook_after_install

hook_before_install() {      # install, before anything is written: e.g. check for leftovers
  :
}

host_timezone() {
  tz="${WCM_TZ:-}"
  [ -n "$tz" ] || tz=$(timedatectl show -p Timezone --value 2>/dev/null) || tz=""
  [ -n "$tz" ] || tz=$(cat /etc/timezone 2>/dev/null) || tz=""
  [ -n "$tz" ] || tz=$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p') || tz=""
  printf '%s' "${tz:-UTC}"
}

# The GUI password is WCM_ADMIN_PASSWORD in .env, in plain text, read on every start
# (ADR 0037): chosen here or random.
hook_configure_env() {       # install, after .env was created: ask for settings, more secrets
  env_set WCM_TZ "$(ask "Time zone for filenames and the GUI [$(host_timezone)]:" "$(host_timezone)")"
  host=$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo localhost)
  env_set WCM_CERT_HOST "$(ask "Name of this server for the HTTPS certificate [$host]:" "$host")"

  [ -z "$(env_get WCM_ADMIN_PASSWORD)" ] || return 0
  if [ -n "$TTY" ]; then
    while :; do
      printf 'Password for the GUI (at least 12 characters: letters, digits, . _ -; empty = generate one): ' >/dev/tty
      stty -echo </dev/tty 2>/dev/null || true
      read -r pw </dev/tty || pw=""
      stty echo </dev/tty 2>/dev/null || true
      printf '\n' >/dev/tty
      [ -n "$pw" ] || break
      if [ "${#pw}" -ge 12 ] && printf '%s' "$pw" | grep -Eq '^[A-Za-z0-9._-]+$'; then
        env_set WCM_ADMIN_PASSWORD "$pw"; PASSWORD_CHOSEN=1; return 0
      fi
      warn "At least 12 characters, only letters, digits, dot, underscore and minus."
    done
  fi
  env_set WCM_ADMIN_PASSWORD "$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 20)"
}
hook_before_first_start() {  # install, right before the first start
  :
}
hook_after_install() {       # install, after the first healthy start: e.g. create the first admin
  if [ -n "$PASSWORD_CHOSEN" ]; then
    info "Sign in with the password you chose (WCM_ADMIN_PASSWORD in .env)."
  else
    printf '\n  Password for the GUI: %s\n' "$(env_get WCM_ADMIN_PASSWORD)"
  fi
  info "To change it: edit WCM_ADMIN_PASSWORD in .env, then: $COMPOSE up -d (this signs everyone out)"
  [ "$(env_get WCM_TLS)" = off ] || printf '\n  The certificate is self-signed: the browser asks once on the first visit.\n'
}
hook_after_update() {        # update, after the app is healthy again
  # Up to 0.7 .env kept only WCM_ADMIN_PASSWORD_HASH (ADR 0037).
  if [ -n "$(env_get WCM_ADMIN_PASSWORD_HASH)" ]; then
    if [ -n "$(env_get WCM_ADMIN_PASSWORD)" ]; then
      tmp=$(mktemp)
      # the hash line and the comment lines of the 0.7 .env.example that describe it
      grep -v -e '^WCM_ADMIN_PASSWORD_HASH=' \
        -e '^# GUI password as a scrypt hash in single quotes' \
        -e '^# the password once. New hash: docker compose exec app python -m app.cli hash-password' \
        -e '^# Plain-text password instead of the hash' .env >"$tmp" && cat "$tmp" >.env
      rm -f "$tmp"
      info "Removed WCM_ADMIN_PASSWORD_HASH from .env: WCM_ADMIN_PASSWORD applies."
    else
      warn "The GUI password is still the old hash (WCM_ADMIN_PASSWORD_HASH), which will be removed."
      info "Put a password into .env as WCM_ADMIN_PASSWORD (at least 12 characters), delete the hash line, then: $COMPOSE up -d"
    fi
  fi
}
app_url() {                  # address shown to the user
  port=$(env_get "${PREFIX}_PORT"); port="${port:-$DEFAULT_PORT}"
  bind=$(env_get "${PREFIX}_BIND"); bind="${bind:-127.0.0.1}"
  if [ "$bind" = 127.0.0.1 ]; then host=127.0.0.1
  else host=$(hostname -I 2>/dev/null | awk '{ print $1 }'); host="${host:-localhost}"
  fi
  scheme=https; [ "$(env_get WCM_TLS)" != off ] || scheme=http
  printf '%s://%s:%s' "$scheme" "$host" "$port"
}
backup_create() {            # backup_create NAME → prints the path of the archive in backups/
  tar_backup "$1"            # default: data dirs, .env and compose files, containers stopped meanwhile
}
backup_restore() {           # backup_restore ARCHIVE: back to the state in the archive (version included)
  tar_restore "$1"
}
app_option() {               # app_option "$@": extra command-line options; return 1 if unknown,
  return 1                   # set EXTRA_SHIFT=1 when the option consumed the next argument
}
# ================================================================ end of app configuration

RAW="https://raw.githubusercontent.com/$REPO"
API="https://api.github.com/repos/$REPO"
VERSION_KEY="${PREFIX}_VERSION"
YES=""
NO_START=""
COMMAND=""
TARGET=""
EXTRA_SHIFT=0
ARGS="$*"                       # for a restart with sudo (options contain no spaces)
START_DIR=$(pwd)
SELF=""                         # path of this script when it runs as a file (not curl | sh)
case "$0" in *setup.sh) [ -f "$0" ] && SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")" ;; esac

info() { printf '› %s\n' "$*"; }
warn() { printf '! %s\n' "$*" >&2; }
die()  { printf '\n✗ %s\n' "$*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }

usage() { sed -n '/^#   \.\/setup\.sh /,/^#   --no-start/s/^#   //p' "$0" 2>/dev/null || true; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --no-start) NO_START=1 ;;
    -h|--help|help) COMMAND=help ;;
    install|update|rollback|status|backup) [ -z "$COMMAND" ] || die "only one command, please"; COMMAND="$1" ;;
    v[0-9]*|[0-9]*) TARGET="${1#v}" ;;
    *) app_option "$@" || die "unknown argument: $1 (see ./setup.sh help)"
       [ "$EXTRA_SHIFT" -eq 0 ] || shift; EXTRA_SHIFT=0 ;;
  esac
  shift
done
if [ "$COMMAND" = help ]; then
  printf '%s – setup.sh\n\n' "$APP_NAME"
  usage
  exit 0
fi

# ---------------------------------------------------------------- questions
# curl … | sh: stdin is the script, so answers come from the terminal (/dev/tty).
TTY=""
if [ -z "$YES" ] && (: </dev/tty) 2>/dev/null; then TTY=1; fi

ask() {  # ask "question" default → answer (without a terminal or with --yes: the default)
  if [ -z "$TTY" ]; then printf '%s' "$2"; return; fi
  printf '%s ' "$1" >/dev/tty
  read -r answer </dev/tty || answer=""
  printf '%s' "${answer:-$2}"
}
confirm() {  # confirm "question" y|n → exit status
  case "$2" in y) hint="[Y/n]" ;; *) hint="[y/N]" ;; esac
  case "$(ask "$1 $hint" "$2")" in [yYjJ]*) return 0 ;; *) return 1 ;; esac
}

# ---------------------------------------------------------------- versions
valid_version() { printf '%s' "$1" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; }
version_lt() {  # version_lt A B: A < B
  [ "$1" = "$2" ] && return 1
  [ "$(printf '%s\n%s\n' "$1" "$2" | sort -t. -k1,1n -k2,2n -k3,3n | head -n 1)" = "$1" ]
}

image_exists() {  # image_exists X.Y.Z: is ghcr.io/$REPO:X.Y.Z published?
  token=$(curl -fsSL "https://ghcr.io/token?scope=repository:$REPO:pull" 2>/dev/null \
    | sed -n 's/.*"token": *"\([^"]*\)".*/\1/p') || token=""
  code=$(curl -s -o /dev/null -w '%{http_code}' -I -H "Authorization: Bearer $token" \
    -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" \
    "https://ghcr.io/v2/$REPO/manifests/$1" 2>/dev/null) || code=""
  [ "$code" = 200 ]
}

latest_release() {  # newest published release whose image exists, or nothing
  v=$(curl -fsSL -H 'Accept: application/vnd.github+json' "$API/releases/latest" 2>/dev/null \
    | sed -n 's/.*"tag_name": *"v\([0-9][0-9.]*\)".*/\1/p' | head -n 1) || v=""
  valid_version "${v:-x}" || return 0
  if image_exists "$v"; then printf '%s' "$v"
  else warn "Release $v is still being built – try again in a few minutes."
  fi
}

releases_between() {  # releases_between OLD NEW → versions with OLD < v <= NEW, oldest first
  curl -fsSL -H 'Accept: application/vnd.github+json' "$API/releases?per_page=100" 2>/dev/null \
    | sed -n 's/.*"tag_name": *"v\([0-9]*\.[0-9]*\.[0-9]*\)".*/\1/p' \
    | sort -u -t. -k1,1n -k2,2n -k3,3n \
    | while read -r v; do
        if version_lt "$1" "$v" && ! version_lt "$2" "$v"; then printf '%s\n' "$v"; fi
      done
}

upgrade_notes() {  # upgrade_notes OLD NEW: "Upgrade notes" of every release in between
  # read from the NEW tag: it carries the notes of all earlier releases, corrections included
  for v in $(releases_between "$1" "$2"); do
    notes=$(curl -fsSL "$RAW/v$2/docs/release-notes/v$v.md" 2>/dev/null | awk '
      /^## / { on = ($0 ~ /^## (Upgrade notes|Beim Update beachten)/); next }
      /<!--/ { skip = 1 } skip { if (/-->/) skip = 0; next }
      on && NF { print "    " $0 }') || notes=""
    if [ -n "$notes" ]; then printf '\n  v%s\n%s\n' "$v" "$notes"; fi
  done
  return 0
}

# ---------------------------------------------------------------- .env
env_get() { [ -f .env ] || return 0; sed -n "s/^$1=//p" .env | tail -n 1 | sed 's/^"\(.*\)"$/\1/'; }
env_set() {  # env_set KEY VALUE: replace or append, keeping permissions and order
  tmp=$(mktemp)
  if grep -q "^$1=" .env; then
    awk -v k="$1" -v v="$2" 'index($0, k "=") == 1 { print k "=" v; next } { print }' .env >"$tmp"
  else
    cat .env >"$tmp"; printf '%s=%s\n' "$1" "$2" >>"$tmp"
  fi
  cat "$tmp" >.env && rm -f "$tmp"
}
random_secret() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex 24
  else LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 48
  fi
}
fill_secrets() {  # replace every value "change-me" with a random secret
  for key in $(sed -n 's/^\([A-Z_][A-Z0-9_]*\)=\(change-me\|bitte-aendern\)$/\1/p' .env); do
    env_set "$key" "$(random_secret)"
  done
}
merge_env_example() {  # add keys that are new in .env.example; existing values stay
  added=""
  for key in $(sed -n 's/^\([A-Z_][A-Z0-9_]*\)=.*/\1/p' .env.example); do
    grep -q "^$key=" .env && continue
    grep "^$key=" .env.example | head -n 1 >>.env
    added="$added $key"
  done
  fill_secrets
  [ -z "$added" ] || info "New in .env:$added (defaults from .env.example – adjust if needed)"
}

# ---------------------------------------------------------------- docker / podman
AS_ROOT=""
[ "$(id -u)" -eq 0 ] || AS_ROOT="sudo"
need_root() {  # need_root "purpose"
  [ -z "$AS_ROOT" ] && return 0
  command -v sudo >/dev/null 2>&1 || die "Root rights are needed for $1, but sudo is missing."
  sudo -n true 2>/dev/null && return 0
  info "sudo is needed for $1." >&2
  sudo -v </dev/tty || die "sudo was not granted."
}

restart_with_sudo() {  # restart_with_sudo "reason": installation owned by root
  if [ -n "$AS_ROOT" ] && [ -n "$SELF" ] && [ -n "$TTY" ] && command -v sudo >/dev/null 2>&1 \
    && confirm "$1 – restart with sudo?" y; then
    cd "$START_DIR"
    # shellcheck disable=SC2086  # options are separate words on purpose
    exec sudo sh "$SELF" $ARGS
  fi
  die "$1 – run it with root rights: sudo sh setup.sh${ARGS:+ $ARGS}"
}

check_writable() {
  for p in . .env compose.yaml .env.example setup.sh; do
    [ ! -e "$p" ] || [ -w "$p" ] || restart_with_sudo "No write access to $(pwd)/$p"
  done
}

find_compose() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"; ENGINE="docker"
  elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
    COMPOSE="podman compose"; ENGINE="podman"
  else
    return 1
  fi
}

setup_engine() {
  command -v curl >/dev/null 2>&1 || die "curl is missing – install it first."
  if ! find_compose; then
    command -v docker >/dev/null 2>&1 && die "Docker is installed but the Compose plugin is missing (package docker-compose-plugin)."
    confirm "Docker is not installed. Install it now with the official script from get.docker.com?" y \
      || die "Docker is required: https://docs.docker.com/engine/install/"
    need_root "installing Docker"
    installer=$(mktemp)
    curl -fsSL https://get.docker.com -o "$installer" || die "Could not download the Docker installer."
    $AS_ROOT sh "$installer" || { rm -f "$installer"; die "Docker installation failed (output above)."; }
    rm -f "$installer"
    $AS_ROOT systemctl enable --now docker >/dev/null 2>&1 || true
    find_compose || die "Docker is installed, but 'docker compose' is still missing."
  fi
  [ "$ENGINE" = podman ] && return 0
  if ! msg=$(docker info 2>&1 >/dev/null); then
    case "$msg" in
      *ermission*denied*)
        need_root "access to Docker ($(id -un) is not in the group 'docker')"
        COMPOSE="sudo $COMPOSE"; ENGINE="sudo $ENGINE"
        info "Without sudo next time: sudo usermod -aG docker $(id -un), then log in again." ;;
      *)
        need_root "starting the Docker service"
        $AS_ROOT systemctl enable --now docker >/dev/null 2>&1 || die "The Docker service does not run: $msg" ;;
    esac
  fi
}

app_state() {  # healthy | starting | unhealthy | restarting | exited | missing …
  id=$($COMPOSE ps -q "$SERVICE" 2>/dev/null | head -n 1)
  [ -n "$id" ] || { echo missing; return; }
  $ENGINE inspect -f '{{.State.Status}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id" 2>/dev/null \
    | awk '$2 >= 3 { print "restarting"; next }
           $1 == "exited" || $1 == "dead" { print $1; next }
           { print ($3 != "" ? $3 : $1) }'
}

wait_healthy() {
  printf '› Waiting for %s to become healthy ' "$APP_NAME"
  waited=0; bad=0
  while [ "$waited" -lt "$WAIT_SECONDS" ]; do
    state=$(app_state)
    case "$state" in
      healthy) printf ' ready.\n'; return 0 ;;
      unhealthy) bad=$((bad + 1)) ;;
      exited|dead|restarting) bad=99 ;;
      *) bad=0 ;;
    esac
    if [ "$bad" -ge 12 ]; then
      printf ' failed (%s).\n\n' "$state"
      $COMPOSE logs --tail 30 "$SERVICE" >&2 || true
      return 1
    fi
    printf '.'; sleep 5; waited=$((waited + 5))
  done
  printf ' not ready after %s s.\n' "$WAIT_SECONDS"
  info "Follow the start: $COMPOSE logs -f $SERVICE"
  return 1
}

# ---------------------------------------------------------------- backups
with_root_fallback() {  # run a command; on failure (files owned by containers) again with sudo
  "$@" 2>/dev/null && return 0
  [ -n "$AS_ROOT" ] || { "$@"; return; }
  need_root "files that belong to the containers"
  $AS_ROOT "$@"
}

tar_backup() {  # tar_backup NAME → prints the archive path; stops the containers while copying
  mkdir -p backups
  file="backups/$1-$(date +%Y%m%d-%H%M%S).tar.gz"
  # The archive holds .env: nobody else may read it, also not while tar writes it.
  rm -f "$file"
  (umask 077 && : >"$file")
  running=$($COMPOSE ps -q 2>/dev/null || true)
  [ -z "$running" ] || $COMPOSE stop >/dev/null 2>&1
  paths=".env compose.yaml"
  for p in compose.override.yaml $DATA_DIRS; do [ ! -e "$p" ] || paths="$paths $p"; done
  # shellcheck disable=SC2086  # paths is a list
  if ! with_root_fallback tar czpf "$file" $paths; then
    rm -f "$file"
    [ -z "$running" ] || $COMPOSE start >/dev/null 2>&1 || true
    die "Backup failed – nothing was changed."
  fi
  [ -z "$AS_ROOT" ] || [ -w "$file" ] || $AS_ROOT chown "$(id -u):$(id -g)" "$file"
  chmod 600 "$file"
  [ -z "$running" ] || $COMPOSE start >/dev/null 2>&1
  printf '%s' "$file"
}

tar_restore() {  # tar_restore ARCHIVE: data dirs, .env and compose files as they were
  tar tzf "$1" >/dev/null || return 1     # a damaged archive must not cost the current data
  # Only root can give files back to another user (WCM_PUID): without it, tar would make all
  # files belong to the user who runs this script.
  owners=$(tar tzvf "$1" --numeric-owner | awk '{ split($2, o, "/"); print o[1] }' | sort -u)
  as_root=""
  if [ "$owners" != "$(id -u)" ] && [ -n "$AS_ROOT" ]; then
    need_root "restoring the owners of the files"; as_root=1
  fi
  $COMPOSE down || return 1
  if [ -n "$as_root" ]; then
    for d in $DATA_DIRS; do $AS_ROOT rm -rf "$d" || return 1; done
    $AS_ROOT tar xzpf "$1" --same-owner --numeric-owner
  else
    for d in $DATA_DIRS; do [ ! -e "$d" ] || with_root_fallback rm -rf "$d" || return 1; done
    tar xzpf "$1" --numeric-owner
  fi
}

prune_backups() {
  # shellcheck disable=SC2012  # file names are generated by this script
  ls -1t backups/pre-update-*.tar.gz 2>/dev/null | tail -n +"$((KEEP_BACKUPS + 1))" \
    | while read -r old; do rm -f "$old"; done
}

# ---------------------------------------------------------------- files of a release
renew_self() {  # renew_self X.Y.Z: replace this script with the one of the release
  if ! curl -fsSL "$RAW/v$1/setup.sh" -o setup.sh.new 2>/dev/null || ! sh -n setup.sh.new 2>/dev/null \
    || ! grep -q '^SETUP_CONTRACT=' setup.sh.new; then
    rm -f setup.sh.new; return 1
  fi
  if [ -f setup.sh ] && cmp -s setup.sh setup.sh.new; then rm -f setup.sh.new; return 0; fi
  chmod +x setup.sh.new && mv setup.sh.new setup.sh   # the running sh keeps reading the old inode
  info "setup.sh renewed from release $1."
}

fetch() {  # fetch X.Y.Z FILE TARGET
  curl -fsSL "$RAW/v$1/$2" -o "$3" || die "Could not download $2 of release $1."
}


folder_has_files() {  # anything here except setup.sh?
  for f in * .[!.]* ..?*; do
    [ -e "$f" ] && [ "$f" != setup.sh ] && return 0
  done
  return 1
}

refuse_checkout() {
  if [ -d .git ] || env_get COMPOSE_FILE | grep -q dev; then
    die "This is a development setup (git checkout / compose.dev.yaml). Update it with git and 'docker compose up -d --build'."
  fi
}

# ================================================================ commands
cmd_install() {
  setup_engine
  # Folder: here if it holds an installation or is empty, otherwise ./<app>
  if [ ! -f .env ] && [ ! -f compose.yaml ]; then
    if [ -f "$APP_SLUG/.env" ]; then cd "$APP_SLUG"
    elif folder_has_files; then mkdir -p "$APP_SLUG" && cd "$APP_SLUG"
    fi
  fi
  [ -f .env ] && die "Already installed in $(pwd) – update with: ./setup.sh update"
  [ -w . ] || restart_with_sudo "No write access to $(pwd)"
  info "Folder: $(pwd)"
  hook_before_install

  eval "version=\${$VERSION_KEY:-}"
  # shellcheck disable=SC2154  # set by eval
  [ -n "$version" ] || version=$(latest_release)
  if [ -z "$version" ] && [ -n "$FALLBACK_VERSION" ]; then
    version="$FALLBACK_VERSION"; warn "Could not ask GitHub for the latest release – installing $version."
  fi
  valid_version "${version:-x}" || die "Could not determine the latest release (GitHub unreachable?). Choose one: $VERSION_KEY=X.Y.Z sh setup.sh"
  step "Installing $APP_NAME $version"

  # only what is missing: a checkout (development) or a prepared folder keeps its files
  [ -f compose.yaml ] || fetch "$version" compose.yaml compose.yaml
  [ -f .env.example ] || fetch "$version" .env.example .env.example
  if [ ! -f setup.sh ]; then
    if [ -n "$SELF" ]; then cp "$SELF" setup.sh; else fetch "$version" setup.sh setup.sh; fi
    chmod +x setup.sh
  fi
  (umask 077 && cp .env.example .env)
  fill_secrets
  env_set "$VERSION_KEY" "$version"
  hook_configure_env
  for d in $DATA_DIRS; do mkdir -p "$d"; done
  mkdir -p backups
  if [ -n "$NO_START" ]; then
    printf '\n✓ Set up in %s (not started). Start: %s up -d\n' "$(pwd)" "$COMPOSE"
    return 0
  fi

  hook_before_first_start
  $COMPOSE pull "$SERVICE"
  $COMPOSE up -d
  wait_healthy || die "$APP_NAME did not start. Logs: $COMPOSE logs $SERVICE"
  hook_after_install
  printf '\n✓ %s %s runs: %s\n' "$APP_NAME" "$version" "$(app_url)"
  printf '  Update later, in %s:  ./setup.sh update\n' "$(pwd)"
}

undo_update() {  # the new version did not start yet: back to the files and the version before
  trap - INT TERM
  for f in .env compose.yaml .env.example; do
    [ ! -f "$f.before-update" ] || mv "$f.before-update" "$f"
  done
  $COMPOSE up -d >/dev/null 2>&1 || true
  # Nothing changed since this backup. As the newest one, it would mislead "rollback".
  rm -f "$archive"
}

cmd_update() {
  [ -f .env ] || die "No installation here (.env missing). Install: ./setup.sh install"
  refuse_checkout
  check_writable
  setup_engine
  installed=$(env_get "$VERSION_KEY")
  valid_version "${installed:-x}" || die "$VERSION_KEY in .env is not a release version: '$installed'"
  target="${TARGET:-$(latest_release)}"
  valid_version "${target:-x}" || die "Could not determine the latest release – give one: ./setup.sh update X.Y.Z"
  if [ "$installed" = "$target" ]; then info "Already on $target."; return 0; fi
  version_lt "$target" "$installed" && die "$target is older than $installed – use ./setup.sh rollback."
  [ -z "$TARGET" ] || image_exists "$target" || die "There is no published image for $target."

  step "Update $installed → $target"
  notes=$(upgrade_notes "$installed" "$target")
  [ -z "$notes" ] || printf '\nUpgrade notes:\n%s\n\n' "$notes"
  confirm "Update now?" y || { info "Cancelled."; return 0; }

  # download first: a failed download must not leave the app stopped
  fetch "$target" compose.yaml compose.yaml.new
  fetch "$target" .env.example .env.example.new
  info "Backup before the update …"
  archive=$(backup_create "pre-update-v$installed")
  info "Backup: $archive"

  cp .env .env.before-update && chmod 600 .env.before-update
  cp compose.yaml compose.yaml.before-update
  [ ! -f .env.example ] || cp .env.example .env.example.before-update
  trap 'undo_update; die "Interrupted – restored the previous state."' INT TERM
  mv compose.yaml.new compose.yaml
  mv .env.example.new .env.example
  merge_env_example
  env_set "$VERSION_KEY" "$target"
  if ! $COMPOSE config -q; then
    undo_update
    die "The new compose.yaml is not valid with this .env – restored the previous state."
  fi
  if ! $COMPOSE pull "$SERVICE"; then
    undo_update
    die "The image of $target could not be loaded – $installed keeps running. Try again later."
  fi
  trap - INT TERM
  renew_self "$target" || warn "setup.sh of $target could not be loaded; the current script stays."

  if $COMPOSE up -d --remove-orphans && wait_healthy; then
    rm -f .env.before-update compose.yaml.before-update .env.example.before-update
    hook_after_update
    prune_backups
    printf '\n✓ Updated to %s: %s\n' "$target" "$(app_url)"
    return 0
  fi
  warn "$APP_NAME $target is not healthy."
  if confirm "Roll back to $installed with the backup from before the update?" y; then cmd_rollback --confirmed
  else info "Later: ./setup.sh rollback"
  fi
  exit 1
}

cmd_rollback() {
  [ -f .env ] || die "No installation here (.env missing)."
  refuse_checkout
  check_writable
  setup_engine
  # shellcheck disable=SC2012  # file names are generated by this script
  archive=$(ls -1t backups/pre-update-v*.tar.gz 2>/dev/null | head -n 1)
  [ -n "$archive" ] || die "No backup from before an update in backups/."
  previous=$(basename "$archive" | sed -n 's/^pre-update-v\([0-9.]*[0-9]\)-.*/\1/p')
  current=$(env_get "$VERSION_KEY")
  if [ "${1:-}" != --confirmed ]; then
    printf '\nRoll back from %s to %s with the data of %s.\n' "$current" "$previous" "$archive"
    printf 'Everything changed since then is lost (a backup of the current state is made first).\n'
    confirm "Roll back now?" n || { info "Cancelled."; return 0; }
  fi
  if safety=$(backup_create "before-rollback-v$current"); then
    info "Backup of the current state: $safety"
  else
    confirm "No backup of the current state could be made. Roll back anyway?" n || die "Cancelled – nothing changed."
  fi
  backup_restore "$archive" || die "Could not restore $archive – the backup of the current state is in backups/."
  mv "$archive" "$archive.rolled-back"
  rm -f .env.before-update compose.yaml.before-update .env.example.before-update
  $COMPOSE pull "$SERVICE" || warn "The image could not be loaded – trying the local one."
  $COMPOSE up -d --remove-orphans
  wait_healthy || die "$APP_NAME $previous is not healthy either. Logs: $COMPOSE logs $SERVICE"
  printf '\n✓ Rolled back to %s: %s\n' "$previous" "$(app_url)"
}

cmd_status() {
  [ -f .env ] || die "No installation here (.env missing)."
  setup_engine
  installed=$(env_get "$VERSION_KEY")
  latest=$(latest_release)
  printf '%s\n  installed: %s\n  latest:    %s\n  state:     %s\n  address:   %s\n\n' \
    "$APP_NAME" "${installed:-?}" "${latest:-unknown}" "$(app_state)" "$(app_url)"
  $COMPOSE ps
  if [ -n "$latest" ] && valid_version "${installed:-x}" && version_lt "$installed" "$latest"; then
    printf '\nVersion %s is available: ./setup.sh update\n' "$latest"
  fi
}

cmd_backup() {
  [ -f .env ] || die "No installation here (.env missing)."
  setup_engine
  file=$(backup_create "$APP_SLUG")
  printf '✓ Backup: %s\n  Copy it to another system as well.\n' "$file"
}

cmd_default() {  # ./setup.sh without a command
  if [ ! -f .env ] && [ ! -f "$APP_SLUG/.env" ]; then cmd_install; return; fi
  [ -f .env ] || cd "$APP_SLUG"
  refuse_checkout
  installed=$(env_get "$VERSION_KEY")
  latest=$(latest_release)
  if [ -z "$latest" ] || ! version_lt "${installed:-0.0.0}" "$latest"; then
    info "$APP_NAME ${installed:-?} is up to date."
  elif [ -n "$TTY$YES" ]; then
    TARGET="$latest"; cmd_update
  else
    info "Version $latest is available (installed: $installed) – update: ./setup.sh update"
  fi
}

case "$COMMAND" in
  install) cmd_install ;;
  update) cmd_update ;;
  rollback) cmd_rollback ;;
  status) cmd_status ;;
  backup) cmd_backup ;;
  "") cmd_default ;;
esac
