# ADR 0002: Runtime versions, package managers and added dependencies

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context

The approved stack names libraries but not runtime versions or package managers. The
developer machine has Python 3.13 installed locally, which must not be modified. Phase 6
will add StatsForecast, Prophet and LightGBM, whose binary wheels historically lag behind
new Python releases.

## Decision

### Backend

- **Python 3.12, inside Docker only** (`python:3.12-slim-bookworm`). `pyproject.toml`
  pins `requires-python = ">=3.12,<3.13"` so the lockfile is resolved for 3.12. The local
  Python installation is not used or changed; the lockfile was generated in a
  `uv:0.13-python3.12` container.
- **uv** manages dependencies (`pyproject.toml` + committed `uv.lock`); images install
  with `uv sync --frozen` into `/opt/venv`, outside the bind-mounted source directory.
- Dependency groups: runtime dependencies, plus a `dev` group (pytest, pytest-asyncio,
  httpx, ruff). Forecasting/ML libraries will be added in Phase 6 as their own group so
  the base image stays lean.
- **ruff** for linting and formatting.

### Frontend

- **Node 22 LTS** (`node:22-alpine`), **npm** with a committed `package-lock.json`.
- Resolved versions at Phase 1: React 19.3, Vite 8, TypeScript 6, Tailwind CSS 4,
  TanStack Query 5, Vitest 5, ESLint 10.
- Dependencies were installed inside a container with `node_modules` in a Docker volume,
  to avoid syncing tens of thousands of files through OneDrive.
- *(Amended during PR #1 review.)* In Compose, `node_modules` is the **named volume**
  `frontend_node_modules`, not an anonymous one: Compose reuses anonymous volumes when it
  recreates a container, so dependency changes were silently ignored after a rebuild. The
  image entrypoint (`frontend/scripts/dev-entrypoint.sh`) compares a SHA-256 stamp of
  `package-lock.json` stored in the volume with the current lockfile and runs `npm ci`
  only when they differ, so ordinary restarts start immediately and lockfile changes are
  always installed. The image writes the same stamp, so a new volume seeded from it does
  not reinstall on first start.

### Dependencies added beyond the approved list

| Dependency | Why |
|---|---|
| `react-router` (v7) | The SRS requires 11 navigable modules; the approved list has no router. React Router is the de facto standard and adds no server requirements. |
| `lucide-react`, `class-variance-authority`, `clsx`, `tailwind-merge`, `tw-animate-css` | Standard runtime dependencies of shadcn/ui components and its default icon set. |
| `pydantic-settings` | Typed settings from environment variables (NFR-12); part of the Pydantic project. |
| `psycopg` 3 | PostgreSQL driver for SQLAlchemy (async and sync) and for Procrastinate later (ADR 0003). |
| `jsdom`, `@testing-library/jest-dom`, `@testing-library/user-event` | DOM environment and matchers for Vitest + React Testing Library. |
| `eslint` + plugins | Frontend linting (from the Vite React template). |

Apache ECharts and Playwright are part of the approved stack but are **not installed in
Phase 1** because nothing uses them yet. ECharts arrives with the first real chart
(Phase 6/8); Playwright with end-to-end tests (Phase 9, or earlier when a user flow
exists to test).

## Consequences

- Phase 6 must confirm wheel availability for StatsForecast, Prophet and LightGBM on
  Python 3.12 before upgrading the runtime.
- Upgrading Python later means changing one `ARG` in `backend/Dockerfile`, the
  `requires-python` bound, and regenerating `uv.lock`.
