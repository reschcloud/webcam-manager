#!/bin/sh
set -eu

DATA_DIR="${WCM_DATA_DIR:-/data}"
CERTS_DIR="${WCM_CERTS_DIR:-/certs}"
PUID="${WCM_PUID:-1000}"
PGID="${WCM_PGID:-1000}"

mkdir -p "$DATA_DIR" "$CERTS_DIR"
chown -h "$PUID:$PGID" "$DATA_DIR" "$CERTS_DIR" 2>/dev/null || true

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
    # This part runs as root on a directory the app user owns. Refuse symlinks,
    # otherwise the app user could make root chown/chmod/overwrite any file.
    for managed in "$CRT" "$KEY"; do
        if [ -L "$managed" ]; then
            echo "error: $managed is a symlink; refusing to manage it as root" >&2
            exit 1
        fi
    done
    if [ ! -s "$CRT" ] || [ ! -s "$KEY" ]; then
        echo "Generating self-signed certificate at $CRT"
        bash /app/scripts/gen-certs.sh "$(dirname "$CRT")" "${WCM_CERT_HOST:-localhost}" "$CRT" "$KEY"
    elif ! openssl x509 -checkend 0 -noout -in "$CRT" >/dev/null 2>&1; then
        echo "Self-signed certificate expired; regenerating $CRT"
        rm -f -- "$CRT" "$KEY"
        FORCE=1 bash /app/scripts/gen-certs.sh "$(dirname "$CRT")" "${WCM_CERT_HOST:-localhost}" "$CRT" "$KEY"
    elif ! openssl x509 -checkend 2592000 -noout -in "$CRT" >/dev/null 2>&1; then
        echo "warning: the TLS certificate expires within 30 days: $CRT" >&2
    fi
    chown -h "$PUID:$PGID" "$CRT" "$KEY" 2>/dev/null || true
    chmod 600 "$KEY" 2>/dev/null || true
    chmod 644 "$CRT" 2>/dev/null || true
fi

if [ "${WCM_TLS_MODE:-self-signed}" != "off" ]; then
    if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups \
        test -r "$WCM_SSL_CERTFILE" -a -r "$WCM_SSL_KEYFILE"; then
        echo "error: runtime UID $PUID cannot read the TLS certificate or key" >&2
        exit 1
    fi
fi

exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python -m app.main
