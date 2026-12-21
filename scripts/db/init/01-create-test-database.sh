#!/bin/sh
# Runs once, when the PostgreSQL data volume is first initialised
# (docker-entrypoint-initdb.d). Creates the separate database used by the backend
# integration tests so they never touch development data (docs/adr/0004).
set -eu

if [ -z "${POSTGRES_TEST_DB:-}" ]; then
  echo "POSTGRES_TEST_DB not set; skipping test database creation."
  exit 0
fi

echo "Creating test database '${POSTGRES_TEST_DB}'"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v test_db="$POSTGRES_TEST_DB" <<'SQL'
SELECT format('CREATE DATABASE %I', :'test_db')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'test_db')\gexec
SQL
