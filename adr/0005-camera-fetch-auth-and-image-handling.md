# 0005 – Camera fetching, authentication and image handling

- Status: accepted
- Date: 2026-11-28

## Context

Cameras expose single JPEG/PNG endpoints and use inconsistent authentication: none,
HTTP Basic, Digest, bearer tokens, query tokens or custom headers. Some use
self-signed TLS certificates or return HTML login pages with HTTP 200.

## Decision

- `httpx` with per-camera `verify_tls` and configurable timeout.
- Auth types: none, basic, digest, bearer, query parameter, custom header. Non-secret
  extra headers are configurable as JSON.
- Redirects follow; responses are streamed and capped at `WCM_MAX_DOWNLOAD_BYTES`.
- Pillow validates every response with a 50 MP decompression-bomb limit.
- JPEG responses are stored byte-for-byte (no re-encoding, EXIF preserved). Other
  formats are converted to JPEG. Invalid/HTML responses are failures.
- A stable `User-Agent: webcam-manager/<version>` is sent.

## Consequences

- Cameras with self-signed certificates work without disabling TLS globally.
- A misconfigured camera is reported as a failure instead of producing broken images.
- Re-encoding is avoided for the common JPEG case, saving CPU and quality.
- Exotic auth (NTLM, form login, mTLS) is not supported; a custom header covers simple
  API keys.

## Alternatives

- `requests`: no async support and weaker connection pooling for many cameras.
- Always re-encode: simpler extension handling but loses quality and metadata.
- Trust `Content-Type`: cameras frequently mislabel responses.
