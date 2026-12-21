# ADR 0001: Modular monolith architecture and code layout

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context

CLAUDE.md section 4 and SRS section 3.10 require a modular monolith: one FastAPI backend,
one React frontend, one PostgreSQL database, background jobs via Procrastinate, and no
microservices, Kafka, Kubernetes or Redis. We need a concrete layout that keeps business
modules separated so the monolith stays maintainable as phases are added.

## Decision

```
backend/app/
  core/       configuration, database engine/sessions, logging, error handling,
              migration-state helpers (no business logic)
  shared/     declarative Base with a constraint naming convention, UUID/timestamp
              mixins, NUMERIC Money/Quantity types, shared Pydantic schemas
  modules/    one package per business module, each with models.py, schemas.py,
              service.py and routes.py as it is implemented
  main.py     create_app() factory; mounts module routers under /api/v1
frontend/src/
  app/        providers, router, app shell, navigation definition
  features/   one folder per feature area (API calls, hooks, components, tests)
  components/ui  shadcn/ui components (copied in, owned by the project)
  lib/        API client, query client, utilities
  pages/      route-level pages
```

Rules:

1. **Routes are thin.** They validate input, resolve dependencies and call a service.
   Business rules live in `service.py` (CLAUDE.md: "Do not put all business logic in API
   route handlers").
2. **Services own transaction boundaries.** The request-scoped session is provided by
   `app.core.database.get_session`; commit/rollback is decided by services.
3. **Modules talk through service functions**, not by querying another module's tables.
4. **Business rules are enforced on the backend.** The frontend never implements a rule
   that is not also enforced server-side.
5. Phase 1 creates empty, docstring-only packages for every module named in CLAUDE.md so
   the layout is fixed from the start; each gains code only in its own phase.
6. The Procrastinate worker will be a second *process* running the same backend code
   (same image, different command), added in Phase 5 when the first job exists. It is not
   a separate service codebase.

## Consequences

- One deployable backend and one database keep checkout transactions simple and atomic
  (CLAUDE.md section 7).
- Module boundaries are conventions, not network boundaries; reviews must check that
  modules do not reach into each other's tables.
- Splitting a module out later would be possible but is explicitly out of scope.
