# 0014 – Testing and CI

- Status: accepted (Python versions and image check changed by ADR 0044)
- Date: 2026-11-28

## Context

Most logic is testable without real cameras or servers, but protocol clients and state
machines are where regressions are expensive. Real FTP/SSH servers are slow and flaky
in CI.

## Decision

- Unit tests for templates, path safety, time slots, crypto, image handling, auth
  building, queue backoff/supersede and state machines.
- Integration tests with `httpx.MockTransport` for camera scenarios and a temporary
  SQLite database for the capture pipeline.
- Web tests with FastAPI `TestClient`: auth redirect, CSRF, login, CRUD, write-only
  secrets, encrypted storage.
- Opt-in protocol tests (`pytest -m protocol`) against `docker-compose.test.yml`
  (SFTP and SSH/SCP); FTPS is supported when `WCM_TEST_FTPS_PORT` is set. Missing
  environment variables skip the tests.
- CI runs Ruff, Pyright (app code), pytest on Python 3.12 and 3.13, plus `alembic
  check` and a Docker build.

## Consequences

- Fast default suite with no external services.
- Protocol code still needs occasional manual verification against real servers.
- Web tests share a module-scoped app; SQLAlchemy metadata is recreated per DB test
  and the Alembic version table is reset to keep migrations consistent.
- Pyright checks `app/`; tests are validated by pytest rather than strict typing.

## Alternatives

- Only unit tests: would miss queue/state integration.
- Real servers in every CI run: too slow and brittle.
- Browser end-to-end tests: high maintenance for a small server-rendered UI.
