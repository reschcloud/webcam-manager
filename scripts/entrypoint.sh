#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

set -eu

DATA_DIR="${WCM_DATA_DIR:-/data}"
CERTS_DIR="${WCM_CERTS_DIR:-$DATA_DIR/certs}"
# WCM_TLS; WCM_TLS_MODE is the name used up to 0.6.
TLS="${WCM_TLS:-${WCM_TLS_MODE:-self-signed}}"
PUID="${WCM_PUID:-1000}"
PGID="${WCM_PGID:-1000}"

mkdir -p "$DATA_DIR" "$CERTS_DIR"
chown -h "$PUID:$PGID" "$DATA_DIR" "$CERTS_DIR" 2>/dev/null || true

# Up to 0.6 the certificates had their own mount at /certs. compose.yaml no longer mounts
# it; paths from an old .env point into data/certs instead (scripts/migrate-to-setup.sh
# moves the files there).
if [ ! -d /certs ]; then
    case "${WCM_SSL_CERTFILE:-}" in /certs/*) WCM_SSL_CERTFILE="$CERTS_DIR/${WCM_SSL_CERTFILE#/certs/}"; export WCM_SSL_CERTFILE ;; esac
    case "${WCM_SSL_KEYFILE:-}" in /certs/*) WCM_SSL_KEYFILE="$CERTS_DIR/${WCM_SSL_KEYFILE#/certs/}"; export WCM_SSL_KEYFILE ;; esac
fi

if [ -z "${WCM_SSL_CERTFILE:-}" ]; then
    WCM_SSL_CERTFILE="$CERTS_DIR/server.crt"
    export WCM_SSL_CERTFILE
fi
if [ -z "${WCM_SSL_KEYFILE:-}" ]; then
    WCM_SSL_KEYFILE="$CERTS_DIR/server.key"
    export WCM_SSL_KEYFILE
fi

if [ "$TLS" = "self-signed" ]; then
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
    elif ! openssl x509 -checkend 2592000 -noout -in "$CRT" >/dev/null 2>&1; then
        # Renew 30 days ahead: the app warns from then on, and a restart is the fix.
        echo "Self-signed certificate expires within 30 days; regenerating $CRT"
        rm -f -- "$CRT" "$KEY"
        FORCE=1 bash /app/scripts/gen-certs.sh "$(dirname "$CRT")" "${WCM_CERT_HOST:-localhost}" "$CRT" "$KEY"
    fi
    chown -h "$PUID:$PGID" "$CRT" "$KEY" 2>/dev/null || true
    chmod 600 "$KEY" 2>/dev/null || true
    chmod 644 "$CRT" 2>/dev/null || true
fi

if [ "$TLS" != "off" ]; then
    if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups \
        test -r "$WCM_SSL_CERTFILE" -a -r "$WCM_SSL_KEYFILE"; then
        echo "error: runtime UID $PUID cannot read the TLS certificate or key" >&2
        exit 1
    fi
fi

exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python -m app.main
