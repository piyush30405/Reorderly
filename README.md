# Reorderly

Agentic AI-Powered Retail Inventory & Wastage Management System

Reorderly is a portfolio-grade inventory platform for a **simulated single supermarket**:
batch-level stock with FEFO allocation, a manual POS with simulated payments, goods
receiving, expiry and wastage monitoring (FreshGuard), demand forecasting, inventory
optimisation and a four-agent AI layer that produces explainable replenishment
recommendations. All operational data is synthetic; nothing here represents a real
store's records.

- Requirements: [`docs/SRS.md`](docs/SRS.md)
- Project rules for contributors and coding agents: [`CLAUDE.md`](CLAUDE.md), [`AGENTS.md`](AGENTS.md)
- Architecture decisions: [`docs/adr/`](docs/adr/README.md)

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Foundation and Docker environment | **Complete** |
| 2 | Authentication and product catalogue | Not started |
| 3 | Inventory batches and goods receiving | Not started |
| 4 | POS, simulated payments, FEFO and approvals | Not started |
| 5 | FreshGuard and notifications | Not started |
| 6 | Demand forecasting and evaluation | Not started |
| 7 | Four-agent orchestration and inventory optimisation | Not started |
| 8 | Dashboard analytics and integration | Not started |
| 9 | Automated testing, documentation and deployment | Not started |

Phase 1 delivers the running skeleton only: no business features or business tables yet.
Every navigation page in the UI is an explicit "Not implemented yet" placeholder.

## Stack

| Layer | Technology |
|---|---|
| Frontend | React 19, TypeScript, Vite, Tailwind CSS 4, shadcn/ui, TanStack Query, React Router |
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy 2 (async, psycopg 3), Alembic |
| Database | PostgreSQL 17 |
| Tooling | Docker Compose, uv, npm, pytest, Vitest, React Testing Library, ruff, ESLint |

Planned for later phases: Procrastinate (jobs), StatsForecast, Prophet, LightGBM, SciPy,
PuLP, Apache ECharts, Playwright, GitHub Actions. See [ADR 0002](docs/adr/0002-runtime-and-tooling.md).

## Getting started

Prerequisites: Docker Desktop (with Compose v2). Nothing else needs to be installed
locally; Python and Node run inside containers.

```bash
cp .env.example .env          # optional: every value has a development default
docker compose up --build     # db, backend (runs migrations) and frontend
```

| Service | URL |
|---|---|
| Web app | http://localhost:5173 |
| API | http://localhost:8000/api/v1 |
| API docs (Swagger UI) | http://localhost:8000/api/v1/docs |
| PostgreSQL (from the host) | `localhost:5433`, database `reorderly` |

The app header shows live backend status, read from the readiness endpoint.

### Health checks

```bash
curl http://localhost:8000/api/v1/health         # liveness: process is up
curl http://localhost:8000/api/v1/health/ready   # readiness: DB reachable and migrated (503 if not)
```

## Running tests

```bash
docker compose run --rm backend pytest            # backend, against real PostgreSQL (reorderly_test)
docker compose run --rm backend ruff check .      # backend lint
docker compose run --rm frontend npm test         # frontend unit/component tests
docker compose run --rm frontend npm run lint
docker compose run --rm frontend npm run typecheck
```

Backend tests use a separate `reorderly_test` database, created automatically the first
time the database volume is initialised. If your volume predates that, recreate it with
`docker compose down -v` (this deletes local development data).

## Database migrations

```bash
docker compose exec backend alembic upgrade head
docker compose exec backend alembic revision --autogenerate -m "describe the change"
docker compose exec backend alembic downgrade -1
```

Migrations are explicit and reviewed; the schema is never created with `create_all()`.

## Repository layout

```
backend/     FastAPI app (app/core, app/shared, app/modules/*), Alembic, pytest suite
frontend/    React app (src/app, src/features, src/components/ui, src/lib, src/pages)
docs/        SRS and architecture decision records (docs/adr)
scripts/     Database init scripts and, later, data generation tooling
```

## Configuration

All configuration comes from environment variables (see [`.env.example`](.env.example)).
Secrets are never committed. The default database password in `docker-compose.yml` is a
local-development placeholder only.
