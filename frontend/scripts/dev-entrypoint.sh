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

exec "$@"
