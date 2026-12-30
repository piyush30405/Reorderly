# AGENTS.md

Guidance for AI coding agents working in this repository.

**Read [`CLAUDE.md`](CLAUDE.md) and [`docs/SRS.md`](docs/SRS.md) first.** They are the
binding project instructions and requirements. This file only adds practical, repository-
specific notes; if anything here seems to conflict with them, they win.

## Current phase

Phase 1 (foundation) is complete. Phase 2 (authentication and product catalogue) is approved
by the owner and in progress, milestone by milestone, as set out in
[`docs/specs/phase-2-specification.md`](docs/specs/phase-2-specification.md); it is not
complete. The catalogue milestones are done: M7 (catalogue schema, migration `0003`) is
merged, and M8 (catalogue and store-settings API, with a central permission-matrix test in
`backend/tests/test_permission_matrix.py`) is on `feature/m8-catalogue-api`. Every new route
must be added to that matrix; the test fails otherwise. Still to do in Phase 2: session
refresh and logout, user management, and the frontend.
**Do not start the next phase without the owner's explicit approval.** Record
technical decisions as ADRs in [`docs/adr/`](docs/adr/README.md); do not edit `CLAUDE.md` or
`docs/SRS.md` to record them.

## How to run things

Everything runs in Docker; do not install or change Python/Node on the host.

```bash
docker compose up --build -d --wait
docker compose run --rm backend pytest
docker compose run --rm backend sh -c "ruff check . && ruff format --check ."
docker compose run --rm frontend npm test
docker compose run --rm frontend sh -c "npm run lint && npm run typecheck"
```

Report the actual output of these commands; never claim a result you did not observe.

## Conventions

- Backend layout and rules: [ADR 0001](docs/adr/0001-modular-monolith.md). Business
  logic goes in `app/modules/<module>/service.py`, never in route handlers.
- Database: [ADR 0003](docs/adr/0003-database-access-and-migrations.md). Every schema
  change is an Alembic revision; use the `Base`, mixins and `Money`/`Quantity` types from
  `app/shared`.
- Errors: raise `app.core.errors.AppError` subclasses; the envelope is in
  [ADR 0005](docs/adr/0005-api-conventions-and-health-checks.md).
- Tests: backend integration tests use real PostgreSQL via `TEST_POSTGRES_DB`
  ([ADR 0004](docs/adr/0004-testing-strategy.md)); never point tests at a database
  whose name does not end in `_test`.
- Database URLs: build them with `Settings.sqlalchemy_database_url` / `URL.create()`, never
  by string interpolation ([ADR 0003](docs/adr/0003-database-access-and-migrations.md)).
- API responses: validate the shape of response bodies before the UI uses them, and use
  `buildHeaders()` rather than spreading `init.headers`
  ([ADR 0005](docs/adr/0005-api-conventions-and-health-checks.md)).
- Frontend: show real backend data or an explicit empty/placeholder state, never
  hardcoded metrics or mock data standing in for missing backend functionality.
- `.gitignore`: Python build directories are anchored to `/backend/`. Do not add bare
  patterns like `lib/` or `*.spec`, which would hide frontend source and test files.
