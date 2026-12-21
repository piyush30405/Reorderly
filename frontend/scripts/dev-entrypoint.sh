#!/bin/sh
# Frontend container entrypoint (development).
#
# node_modules lives in a named Docker volume that survives container recreation and
# image rebuilds. This script keeps it in step with package-lock.json:
#   - if the volume was installed from the current lockfile, start immediately;
#   - otherwise (first run, or package-lock.json changed) run `npm ci`, then record the
#     lockfile hash so later restarts skip the install.
# See docs/adr/0002.
set -eu

STAMP="node_modules/.package-lock.sha256"

if [ -f "$STAMP" ] && sha256sum -c "$STAMP" >/dev/null 2>&1; then
  echo "[dev-entrypoint] node_modules matches package-lock.json; skipping install"
else
  echo "[dev-entrypoint] package-lock.json changed or node_modules is new; running npm ci"
  npm ci --no-audit --no-fund
  sha256sum package-lock.json > "$STAMP"
  echo "[dev-entrypoint] dependencies installed"
fi

# Before starting the dev server, wait for backend *liveness* (WAIT_FOR_URL), not
# readiness: the UI must start even when the database is down so it can show that state.
# The wait is bounded; on timeout Vite starts anyway and the UI reports the backend as
# unreachable until it responds. Other commands (`npm test`, `npm run lint`) never wait.
case "$*" in
  "npm run dev"*)
    if [ -n "${WAIT_FOR_URL:-}" ]; then
      timeout="${WAIT_FOR_TIMEOUT_SECONDS:-120}"
      waited=0
      echo "[dev-entrypoint] waiting up to ${timeout}s for backend liveness at ${WAIT_FOR_URL}"
      until wget -q -T 3 -O /dev/null "$WAIT_FOR_URL" 2>/dev/null; do
        if [ "$waited" -ge "$timeout" ]; then
          echo "[dev-entrypoint] backend not live after ${timeout}s; starting anyway"
          break
        fi
        sleep 2
        waited=$((waited + 2))
      done
      if [ "$waited" -lt "$timeout" ]; then
        echo "[dev-entrypoint] backend is live"
      fi
    fi
    ;;
esac

exec "$@"
