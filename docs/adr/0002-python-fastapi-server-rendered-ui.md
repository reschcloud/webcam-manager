# 0002 – Python, FastAPI and a server-rendered UI

- Status: accepted (Python version changed by ADR 0044)
- Date: 2026-11-28

## Context

The tool needs HTTP clients with several auth schemes, FTP(S), SSH-based protocols,
image processing, scheduling and a small administration UI. The deployment target is a
single Docker container on a NAS, Raspberry Pi or small VM.

## Decision

Use Python 3.12 with FastAPI, Uvicorn and Jinja2 templates. No SPA framework and no
frontend build step. Assets are served locally; there is no CDN dependency.

## Consequences

- Mature libraries exist for every protocol (`httpx`, `ftplib`, `paramiko`, `scp`).
- One language and one process for API, scheduler and workers.
- Server-rendered forms require explicit CSRF handling and full page reloads.
- The image is larger than a Go binary but remains small enough for the target hosts.

## Alternatives

- Node/TypeScript: weaker FTP/SSH ecosystem and more moving parts.
- Go: excellent single binary, but more work for the UI and image handling.
- React SPA: unnecessary complexity for a small admin interface and complicates CSP.
