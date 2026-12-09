#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

# Generate the self-signed certificate used by the container.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./scripts/gen-certs.sh [DIR] [HOST] [CERT] [KEY] [options]

Generate a self-signed TLS certificate.

Positional arguments (optional, kept for compatibility):
  DIR      Certificate directory (default: certs)
  HOST     Certificate hostname / SAN (default: localhost)
  CERT     Certificate file (default: DIR/server.crt)
  KEY      Private key file (default: DIR/server.key)

Options:
  --dir DIR        Same as the DIR positional argument
  --host HOST      Same as the HOST positional argument
  --cert FILE      Same as the CERT positional argument
  --key FILE       Same as the KEY positional argument
  --force          Overwrite an existing certificate (also FORCE=1)
  -h, --help       Show this help and exit

Environment:
  WCM_TLS_SAN      Extra SAN entries, e.g. DNS:cams.example.com,IP:192.168.1.10
EOF
}

DIR=""
HOST=""
CRT=""
KEY=""
FORCE="${FORCE:-0}"
POSITIONAL=()

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --force) FORCE=1; shift ;;
        --dir) [ $# -ge 2 ] || { echo "error: --dir requires a value" >&2; exit 1; }; DIR="$2"; shift 2 ;;
        --dir=*) DIR="${1#*=}"; shift ;;
        --host) [ $# -ge 2 ] || { echo "error: --host requires a value" >&2; exit 1; }; HOST="$2"; shift 2 ;;
        --host=*) HOST="${1#*=}"; shift ;;
        --cert) [ $# -ge 2 ] || { echo "error: --cert requires a value" >&2; exit 1; }; CRT="$2"; shift 2 ;;
        --cert=*) CRT="${1#*=}"; shift ;;
        --key) [ $# -ge 2 ] || { echo "error: --key requires a value" >&2; exit 1; }; KEY="$2"; shift 2 ;;
        --key=*) KEY="${1#*=}"; shift ;;
        --) shift; POSITIONAL+=("$@"); break ;;
        -*) echo "error: unknown option: $1 (try --help)" >&2; exit 1 ;;
        *) POSITIONAL+=("$1"); shift ;;
    esac
done

if [ "${#POSITIONAL[@]}" -gt 4 ]; then
    echo "error: too many arguments (try --help)" >&2
    exit 1
fi
POS=0
if [ -z "$DIR" ] && [ "$POS" -lt "${#POSITIONAL[@]}" ]; then
    DIR="${POSITIONAL[$POS]}"
    POS=$((POS + 1))
fi
if [ -z "$HOST" ] && [ "$POS" -lt "${#POSITIONAL[@]}" ]; then
    HOST="${POSITIONAL[$POS]}"
    POS=$((POS + 1))
fi
if [ -z "$CRT" ] && [ "$POS" -lt "${#POSITIONAL[@]}" ]; then
    CRT="${POSITIONAL[$POS]}"
    POS=$((POS + 1))
fi
if [ -z "$KEY" ] && [ "$POS" -lt "${#POSITIONAL[@]}" ]; then
    KEY="${POSITIONAL[$POS]}"
fi

DIR="${DIR:-certs}"
HOST="${HOST:-localhost}"
CRT="${CRT:-$DIR/server.crt}"
KEY="${KEY:-$DIR/server.key}"

command -v openssl >/dev/null 2>&1 || { echo "error: openssl is required" >&2; exit 1; }

mkdir -p "$(dirname "$CRT")" "$(dirname "$KEY")"

if [ -s "$CRT" ] && [ -s "$KEY" ] && [ "$FORCE" != "1" ]; then
    echo "Certificate already exists: $CRT"
    exit 0
fi

if printf '%s' "$HOST" | grep -Eq '^[0-9]+(\.[0-9]+){3}$'; then
    SAN="IP:$HOST,IP:127.0.0.1"
else
    SAN="DNS:$HOST,IP:127.0.0.1"
fi
if [ -n "${WCM_TLS_SAN:-}" ]; then
    SAN="$SAN,$WCM_TLS_SAN"
fi

openssl req -x509 -nodes -newkey rsa:2048 -sha256 -days 825 \
    -keyout "$KEY" -out "$CRT" \
    -subj "/CN=$HOST" \
    -addext "subjectAltName=$SAN"

chmod 600 "$KEY"
chmod 644 "$CRT"
echo "Generated $CRT and $KEY (SAN: $SAN)"
