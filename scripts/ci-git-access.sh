#!/usr/bin/env bash
# CI only: let git (and so uv and pip) read the private galaxy-standards repo with the
# read-only SUITE_GIT_TOKEN secret (docs/ci.md). Rewrites only that repo's URL; pip lower-cases
# the owner, so both spellings are covered. The token is never printed.
set -euo pipefail
if [ -z "${SUITE_GIT_TOKEN:-}" ]; then
  echo "SUITE_GIT_TOKEN is not set: add it as a repository secret (galaxy-standards docs/ci.md)" >&2
  exit 1
fi
for owner in JPKell jpkell; do
  git config --global --add "url.https://x-access-token:${SUITE_GIT_TOKEN}@github.com/JPKell/galaxy-standards.insteadOf" \
    "https://github.com/${owner}/galaxy-standards"
done
