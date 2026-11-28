#!/bin/sh
set -eu

DATA_DIR="${WCM_DATA_DIR:-/data}"
CERTS_DIR="${WCM_CERTS_DIR:-/certs}"
PUID="${WCM_PUID:-1000}"
PGID="${WCM_PGID:-1000}"

mkdir -p "$DATA_DIR" "$CERTS_DIR"
chown "$PUID:$PGID" "$DATA_DIR" "$CERTS_DIR" 2>/dev/null || true

if [ -z "${WCM_SSL_CERTFILE:-}" ]; then
    WCM_SSL_CERTFILE="$CERTS_DIR/server.crt"
    export WCM_SSL_CERTFILE
fi
if [ -z "${WCM_SSL_KEYFILE:-}" ]; then
    WCM_SSL_KEYFILE="$CERTS_DIR/server.key"
    export WCM_SSL_KEYFILE
fi

if [ "${WCM_TLS_MODE:-self-signed}" = "self-signed" ]; then
    CRT="$WCM_SSL_CERTFILE"
    KEY="$WCM_SSL_KEYFILE"
    if [ ! -s "$CRT" ] || [ ! -s "$KEY" ] || ! openssl x509 -checkend 0 -noout -in "$CRT" >/dev/null 2>&1; then
        echo "Generating self-signed certificate at $CRT"
        sh /app/scripts/gen-certs.sh "$(dirname "$CRT")" "${WCM_CERT_HOST:-localhost}" "$CRT" "$KEY"
        chown "$PUID:$PGID" "$CRT" "$KEY" 2>/dev/null || true
    elif ! openssl x509 -checkend 2592000 -noout -in "$CRT" >/dev/null 2>&1; then
        echo "warning: the TLS certificate expires within 30 days: $CRT" >&2
    fi
fi

exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python -m app.main
