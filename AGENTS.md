# Agent rules for ai-debate

Adapted from `~/repos/galaxy-standards/AGENTS.md` and its app template.

## Commands

- `make test`: all legacy and suite tests; starts disposable Postgres on loopback port 55402.
- `make lint`: Python checks and TypeScript.
- `make ci`: local test, build, browser, dependency and conformance gates before pushing.
- `make check`: suite conformance; must pass before deployment.
- `make browser`: real-CSP HTTPS smoke test using synthetic sessions and fake models.
- `uv run app openapi`: regenerate the committed API document.
- `uv run app migrate`: apply reviewed Alembic migrations using file-backed credentials.

## Layout

- `app/suite/`: new async Postgres backend, suite-auth wiring and orchestration.
- `app/suite/migrations/`: frozen Alembic revisions; never edit one that has shipped.
- `web/`: React, TypeScript and shared suite UI. Colours, sizes and fonts come from tokens.
- `prompts/`: versioned prompt text. JSON-encoded fragments preserve exact legacy whitespace.
- `tests/`: legacy parity tests plus new Postgres, migration, auth and event contracts.
- The older `app/` modules, templates, static files, launchers and copied `.agents/` tooling
  are retained as parity/rollback references until migration closes; they are not wired into
  the suite entry point. Use native uv/ruff/pytest commands; the project-dev MCP is retired.

## Rules

Preserve every app feature during migration. Write tests before changing behaviour. Keep
functions documented. Validate ownership on every API read/write and stream. Use suite-auth,
standard error envelopes and transactional outbox events; never publish content in events.
Install shared packages at pinned versions; never copy their implementations. Do not print
or read secret values; check names only and use hidden suite-secrets prompts. Keep data and
migration reports out of git. Do not remove legacy deployment artifacts until the owner
approves removal after the off-site restore drill. Do not skip tests to make checks pass.

## Suite standards

The owner approved the [migration plan](docs/migration.md) on 2026-12-15, including its new
dependencies/schema and theme mapping. Source decisions live in
`~/repos/galaxy-standards/audit/decisions.md`; do not contradict one without a new owner decision.
Before changing structure, styling, auth, logging, Docker or docs, read the matching file in
`~/repos/galaxy-standards/docs/`. The target is 0.1.7. `standards.lock` records the validated
code baseline; live deployment and operational verification are separate gates in the plan.

To update the standards: read CHANGELOG migration notes in order, update pinned packages,
apply the changes, run conformance without blanket exceptions, then update standards.lock.
Upstream changes to a standard/package need a version bump, migration notes and tests.
Ask before production switchover, nginx changes, shared interfaces beyond the approved plan,
new scope, upstream pushes or deleting data.
