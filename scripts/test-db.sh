#!/usr/bin/env bash
# Throwaway Postgres 18 for tests (docs/testing.md TEST-002). Prints the URL to use.
# Data lives in tmpfs and is gone when the container stops: `docker stop <app>-test-pg`.
set -euo pipefail
name="${APP:-example}-test-pg"
port=${TEST_PG_PORT:-55499}
if ! docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null | grep -q true; then
  docker run -d --rm --name "$name" -p "127.0.0.1:$port:5432" --tmpfs /var/lib/postgresql \
    -e POSTGRES_PASSWORD=test -e POSTGRES_DB=app_test postgres:18 >/dev/null
  for _ in $(seq 1 60); do
    docker exec "$name" pg_isready -U postgres -d app_test >/dev/null 2>&1 && break
    sleep 0.5
  done
fi
echo "postgresql+asyncpg://postgres:test@127.0.0.1:$port/app_test"
