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
- Tests receive it through `TEST_DATABASE_URL`. The suite **refuses to run** if the
  variable is missing or the database name does not end in `_test`, because the fixtures
  migrate the schema down and up.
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
- Existing Compose volumes created before this script existed will not have
  `reorderly_test`; recreate the volume (`docker compose down -v`) or create it manually.
