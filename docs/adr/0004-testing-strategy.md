# ADR 0004: Testing strategy

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context

CLAUDE.md section 9 lists tests that depend on real database behaviour: concurrent
checkout, row locks, inventory ledger consistency, alert deduplication via partial unique
indexes. SQLite or mocks cannot reproduce PostgreSQL locking, `NUMERIC` semantics or
partial indexes, so tests against them would pass while production fails.

## Decision

### Backend

- **Integration tests run against real PostgreSQL**: a dedicated database,
  `reorderly_test`, on the same Compose `db` service. It is created on first volume
  initialisation by `scripts/db/init/01-create-test-database.sh`.
- *(Amended during PR #1 review.)* The test URL is built like the application's: the
  `POSTGRES_*` connection parts with `TEST_POSTGRES_DB` as the database name
  (`TEST_DATABASE_URL` is an optional full-URL override). The suite **refuses to run** if
  neither is set or the database name does not end in `_test`, because the fixtures
  migrate the schema down and up. The guard checks only the name: never point it at a
  shared server whose database happens to end in `_test`.
- Failure modes are tested against real behaviour: a refused port (instant failure) and a
  TCP server that accepts connections but never answers (the hang a real outage
  produces), which proves the readiness timeout bounds the request.
- A throwaway login role with a password full of URL-reserved characters verifies that
  real connections work through `Settings` (dropped again after the test).
- Each session starts with `alembic downgrade base` + `upgrade head`, so tests always run
  against the real migration history rather than `create_all()`.
- HTTP tests use `httpx.AsyncClient` with `ASGITransport` against `create_app()`, so no
  server process is needed; each test gets its own engine, disposed afterwards.
- Run with `docker compose run --rm backend pytest`.

Later phases will add per-test isolation (transaction rollback or table truncation) once
business tables exist, and multi-connection tests for concurrent checkout.

### Frontend

- **Vitest + React Testing Library** in jsdom; `fetch` is stubbed per test. Tests assert
  on accessible roles and text, not implementation details.
- Run with `docker compose run --rm frontend npm test`.

### End-to-end

- **Playwright** is deferred until there is a user flow worth testing end-to-end (Phase 4
  checkout at the latest, Phase 9 for the full suite). Phase 1 verified the running stack
  manually in a browser.

## Consequences

- Backend tests require Docker (or another reachable PostgreSQL with a `_test` database).
- Tests exercise the same driver, SQL dialect and migrations as production.
- *(Amended during PR #1 review.)* The init script only runs when the volume is first
  created, so older volumes (or a renamed `POSTGRES_DB`) lack the test database. The test
  session therefore creates it on demand (`ensure_test_database_exists` in
  `tests/conftest.py`): only names ending in `_test`, never dropping anything. No volume
  reset is needed.
