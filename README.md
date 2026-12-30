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
| 2 | Authentication and product catalogue | **In progress** |
| 3 | Inventory batches and goods receiving | Not started |
| 4 | POS, simulated payments, FEFO and approvals | Not started |
| 5 | FreshGuard and notifications | Not started |
| 6 | Demand forecasting and evaluation | Not started |
| 7 | Four-agent orchestration and inventory optimisation | Not started |
| 8 | Dashboard analytics and integration | Not started |
| 9 | Automated testing, documentation and deployment | Not started |

Phase 1 delivered the running skeleton. Phase 2 has so far added, in the backend only:

- the authentication and audit tables (migration `0002`: users, refresh-token families and
  refresh tokens, login attempts, audit log; the refresh-token tables are not used yet);
- sign-in (`POST /api/v1/auth/login`) with short-lived access tokens, `GET /api/v1/auth/me`,
  and role checks that re-read the user from the database on every request;
- an audit log of authentication and catalogue changes;
- the `create-owner` command for the first owner account (see "First-time setup" below);
- the product catalogue (migration `0003`: categories seeded with the SRS expiry warning
  windows, products, and `pg_trgm` search indexes) and its API: categories
  (`/api/v1/categories`; owners create and edit, everyone signed in reads), products
  (`/api/v1/products`: create, view, edit, deactivate and reactivate, with SKUs kept reserved;
  owners only for changes), product listing with status and category filters, and search by
  name or SKU (`/api/v1/products/search`), paginated;
- read-only store settings (`GET /api/v1/settings/store`: timezone, currency and display
  locale).

Not built yet: session refresh and logout, user management, and the web sign-in, Products and
Settings pages. Every navigation page in the UI is still an explicit "Not implemented yet"
placeholder. The API is documented at `/api/v1/docs`.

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
cp .env.example .env          # optional: .env.example matches the built-in defaults
docker compose up --build     # db, backend (runs migrations) and frontend
```

| Service | URL |
|---|---|
| Web app | http://localhost:5173 |
| API | http://localhost:8000/api/v1 |
| API docs (Swagger UI) | http://localhost:8000/api/v1/docs |
| PostgreSQL (from the host) | `127.0.0.1:5433`, database `reorderly`, user `reorderly` |

All published ports bind to `127.0.0.1`, so the services are reachable from this machine
only, not from other devices on your network. Containers still talk to each other by
service name (`db`, `backend`).

The app header shows live backend status, read from the readiness endpoint.

### Changing database credentials

PostgreSQL stores `POSTGRES_USER` and `POSTGRES_PASSWORD` **only when the `pgdata` volume
is first created**. Editing them in `.env` afterwards does not change the existing
database, and the backend will then fail to authenticate. To change them deliberately,
either:

- **keep your data:** change the password inside the database first, then update `.env`
  to match and recreate the containers:
  ```bash
  docker compose exec db psql -U reorderly -d reorderly -c "ALTER ROLE reorderly PASSWORD 'new-password'"
  docker compose up -d
  ```
- **or start over:** `docker compose down -v` deletes the volumes, **including all local
  database data**, and the next `docker compose up` initialises them with the new values.

Passwords may contain URL-reserved characters such as `@ : / # ? %`; the backend builds
its connection URL with SQLAlchemy's `URL.create()`. In `.env`, write a literal `$` as
`$$` (Docker Compose variable syntax).

### Frontend dependencies

`node_modules` lives in the named Docker volume `frontend_node_modules`. When
`package-lock.json` changes (for example after `docker compose exec frontend npm install
<package>`, or a `git pull`), the frontend container runs `npm ci` on its next start;
ordinary restarts skip the install. No manual volume cleanup is needed.

### Health checks

```bash
curl http://localhost:8000/api/v1/health         # liveness: process is up
curl http://localhost:8000/api/v1/health/ready   # readiness: DB reachable and migrated (503 if not)
```

The backend's Compose health check uses **readiness**, so `docker compose ps` shows it
unhealthy while the database is down. Startup only depends on **liveness**: the backend
API and the frontend start even when PostgreSQL is unavailable, and the UI shows
"Database unavailable" until it returns, then recovers by itself. If migrations could not
run at startup, apply them once the database is back:

```bash
docker compose exec backend alembic upgrade head
```

### First-time setup: create the owner account

A new database has no accounts, and there is no default user or password. Once the stack
is up and `GET /api/v1/health/ready` returns 200, create the first owner:

```bash
docker compose exec backend python -m app.modules.auth.cli create-owner --email owner@example.com --name "Store Owner"
```

Enter the password twice when prompted (12–128 characters; input is hidden). For scripted
setups, add `--password-stdin` and pipe the password in on one line (use
`docker compose exec -T` so Compose passes the pipe through). The password is never
accepted as a command-line argument.

| Exit code | Meaning |
|---|---|
| `0` | Owner created, or an active owner already exists (nothing changed; safe to re-run) |
| `1` | Invalid options, name or email; the email belongs to an existing account; the password is invalid, empty or the two entries differ; or aborted (Ctrl-C or end of input). Nothing changed |
| `2` | Invalid configuration (including a malformed `DATABASE_URL`), database unreachable or not migrated, lock not obtained in time (another account change in progress), another database error, or an unexpected error. Nothing changed; fix the cause and try again |

The command only ever creates one new account and never changes existing ones. Rules and
design: [ADR 0006](docs/adr/0006-authentication-and-rbac.md), "Owner bootstrap and first
login". The web sign-in page is not built yet; for now, sign in through the API
(`POST /api/v1/auth/login`, also available in the Swagger UI).

## Running tests

```bash
docker compose run --rm backend pytest            # backend, against real PostgreSQL (reorderly_test)
docker compose run --rm backend ruff check .      # backend lint
docker compose run --rm frontend npm test         # frontend unit/component tests
docker compose run --rm frontend npm run lint
docker compose run --rm frontend npm run typecheck
```

Backend tests use a separate `reorderly_test` database. It is created when the database
volume is first initialised, and the test suite also creates it on demand if it is
missing (for example on a volume created earlier), so no volume reset is needed.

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
Secrets are never committed. The default database password (identical in
`docker-compose.yml` and `.env.example`) is a local-development value for a database that
is only reachable from `127.0.0.1`; use a strong, unique password anywhere else.
