# ADR 0005: API conventions, error envelope and health checks

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context

SRS section 11 places all endpoints under `/api/v1`. NFR-01 requires input validation
and structured errors. Phase 1 exit criteria require health checks and frontend-backend
communication. The SRS does not define the error format or health semantics.

## Decision

### Paths

- Every endpoint is mounted under `/api/v1`. OpenAPI and Swagger UI are served at
  `/api/v1/openapi.json` and `/api/v1/docs`.
- In development the browser calls the API through the Vite dev-server proxy (`/api` →
  `http://backend:8000`), so the frontend and API share an origin. CORS is still
  configured from `CORS_ORIGINS` for direct calls.

### Error envelope

Every non-2xx response has the same shape:

```json
{ "error": { "code": "validation_error", "message": "Request validation failed", "details": [...] } }
```

- `code` is a stable, machine-readable string; `message` is human-readable; `details` is
  optional structured data (for validation errors, a list of `{location, message, type}`).
- Services raise subclasses of `app.core.errors.AppError` with their own `status_code` and
  `code`, so route handlers do not build error responses.
- Unhandled exceptions are logged server-side with a traceback and returned as
  `500 internal_error` **without** internal details.

### Health checks

| Endpoint | Meaning | Touches DB | Failure |
|---|---|---|---|
| `GET /api/v1/health` | Liveness: the process is running | No | n/a |
| `GET /api/v1/health/ready` | Readiness: DB answers `SELECT 1` and its Alembic revision equals the code's head | Yes | `503` with the same body shape |

- Readiness is bounded by `READINESS_TIMEOUT_SECONDS` (default 3s) so it never hangs.
- Error details are reduced to the exception class name (for example `OperationalError`).
  Hostnames, usernames and connection strings never reach the client (verified by test).
- Docker Compose uses **readiness** as the backend health check, so `docker compose ps`
  and monitoring show the backend unhealthy whenever the database is down.
- *(Amended during PR #1 review.)* **Startup depends on liveness, never on readiness.**
  The UI must start during a database outage so it can report it:
  - the backend depends on `db` being *started*, not healthy;
    `backend/scripts/dev-start.sh` retries `alembic upgrade head` (15 attempts, 5-second
    connect timeout) and then starts the API even if migrations could not run;
  - the frontend depends on the backend being *started*; its entrypoint waits (up to
    150 s) for `GET /api/v1/health` before starting Vite.

  If migrations were skipped because the database was down, readiness reports
  `migrations pending` once the database returns; apply them with
  `docker compose exec backend alembic upgrade head` (or restart the backend).
  Verified by making PostgreSQL refuse the app database during a cold start: the
  frontend started, showed "Database unavailable", and recovered without restarts.
- The frontend polls readiness every 15 seconds and shows one of: checking, connected,
  database unavailable, migrations pending, unexpected response, unreachable.

### Frontend response handling *(amended during PR #1 review)*

- **Response bodies are validated at runtime before use.** A 503 can come from something
  other than the backend (proxy, load balancer, maintenance page), so `fetchReadiness`
  checks the body with `isReadiness()`; invalid JSON or an unexpected structure becomes an
  `ApiError` with code `invalid_response` instead of a value the UI would crash on.
- **A top-level error boundary** (`src/components/AppErrorBoundary.tsx`) wraps the app, so
  any remaining render error shows a recoverable "Something went wrong / Reload" screen
  rather than a blank page. Error details are logged to the console, not displayed.
- **Request headers are normalised with the `Headers` API** (`buildHeaders()`), which
  accepts a `Headers` instance, a plain object or `[name, value]` pairs. Object spread is
  not used: spreading a `Headers` instance copies nothing and would drop `Authorization`
  or CSRF headers.

## Consequences

- Frontend code can rely on one error shape (`ApiError` in `src/lib/api-client.ts`).
- Readiness doubles as a deployment guard against missing migrations.
