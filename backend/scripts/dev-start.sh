#!/bin/sh
# Backend container start command (development).
#
# 1. Apply migrations, retrying while PostgreSQL starts up (on a first run the database
#    can take several seconds to initialise).
# 2. Start the API whether or not migrations succeeded. Liveness (/api/v1/health) is then
#    available immediately; readiness (/api/v1/health/ready) keeps reporting not_ready
#    (HTTP 503) until the database is reachable and at the migration head, so the problem
#    stays visible in the UI and to monitoring instead of silently preventing startup.
#
# If migrations were skipped because the database was down, apply them once it is back:
#   docker compose exec backend alembic upgrade head     (or: docker compose restart backend)
# See docs/adr/0005.
set -u

# Worst case before the API starts: attempts x (5s connect timeout + delay), about 105s.
max_attempts="${MIGRATION_MAX_ATTEMPTS:-15}"
retry_delay="${MIGRATION_RETRY_DELAY_SECONDS:-2}"
attempt=1

until alembic upgrade head; do
  if [ "$attempt" -ge "$max_attempts" ]; then
    echo "[dev-start] WARNING: migrations not applied after ${max_attempts} attempts." \
      "Starting the API anyway; /api/v1/health/ready reports not_ready until the" \
      "database is reachable and migrated."
    break
  fi
  echo "[dev-start] database not ready (attempt ${attempt}/${max_attempts});" \
    "retrying in ${retry_delay}s"
  attempt=$((attempt + 1))
  sleep "$retry_delay"
done

# --no-proxy-headers: the client IP is always the direct peer, so a forged X-Forwarded-For
# can never reach the login limiter or the audit log (docs/adr/0006, specification 9.1).
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-proxy-headers --reload --reload-dir app
