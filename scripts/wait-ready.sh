#!/usr/bin/env sh
# Waits up to 60 s for /health/ready to answer 200 (ok or degraded).
port="${HOST_PORT:-42002}"
i=0
while [ "$i" -lt 30 ]; do
  if curl -fsS "http://127.0.0.1:${port}/health/ready" >/dev/null 2>&1; then
    echo "ready"
    exit 0
  fi
  i=$((i + 1))
  sleep 2
done
echo "not ready after 60 s: run 'make rollback'" >&2
exit 1
