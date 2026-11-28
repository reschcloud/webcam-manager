#!/usr/bin/env bash
set -euo pipefail

DIR="${1:-certs}"
HOST="${2:-localhost}"
CRT="${3:-$DIR/server.crt}"
KEY="${4:-$DIR/server.key}"

mkdir -p "$(dirname "$CRT")" "$(dirname "$KEY")"

if [ -s "$CRT" ] && [ -s "$KEY" ] && [ "${FORCE:-0}" != "1" ]; then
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
