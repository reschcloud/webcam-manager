# 0010 – TLS modes and reverse proxy

- Status: accepted
- Date: 2026-11-28

## Context

The tool must be usable on a LAN without external certificate infrastructure, but
should also support a proper TLS reverse proxy and hostnames.

## Decision

Three modes via `WCM_TLS_MODE`:

- `self-signed` (default): the entrypoint generates a certificate with SANs for the
  configured host and `127.0.0.1`, 825 days, and regenerates it at startup when it
  is missing or expires within 30 days.
- `custom`: user-provided certificate and key paths.
- `off`: plain HTTP, intended only with a proxy bound to localhost or a private
  network.

`WCM_CERT_HOST` and `WCM_TLS_SAN` control generated SANs. `WCM_COOKIE_SECURE` stays
true behind a TLS proxy. README documents Caddy and nginx examples, forwarded headers,
HSTS and sub-path deployment (`WCM_ROOT_PATH`).

## Consequences

- Zero-configuration HTTPS on first install, with a browser warning.
- No automatic ACME handling; a reverse proxy is recommended for trusted certificates.
- Uvicorn reads the certificate only at startup. The app records the expiry of the
  served certificate and raises a `tls_expiring` event (dashboard and notification)
  30 days ahead; a renewed custom certificate needs a container restart.
- Turning TLS off must be paired with a restricted publish address to avoid exposing
  plaintext credentials.
- Certificate regeneration is local and does not require restarting the proxy.

## Alternatives

- Require a user-provided certificate: higher friction.
- Built-in ACME: needs ports 80/443, domain control and more moving parts.
- Plain HTTP only: unacceptable for credentials.
