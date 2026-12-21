# Reorderly backend

FastAPI modular monolith. See the root [README](../README.md) for how to run the stack and
[docs/adr](../docs/adr) for architectural decisions.

## Layout

```
app/
  core/       settings, database engine, logging, error handling, migration helpers
  shared/     declarative base, naming conventions, shared column types
  modules/    one package per business module (models, schemas, service, routes)
  main.py     application factory; mounts routers under /api/v1
alembic/      migration environment and versions
tests/        pytest suite; runs against a real PostgreSQL test database
```

Route handlers stay thin. Business rules live in each module's `service.py`.

## Common commands (run from the repository root)

```
docker compose exec backend alembic upgrade head
docker compose exec backend alembic revision --autogenerate -m "describe change"
docker compose run --rm backend pytest
docker compose run --rm backend ruff check .
```
