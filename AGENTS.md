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

This app follows suite-standards (`~/repos/galaxy-standards`, or
`https://github.com/JPKell/galaxy-standards`). The version it meets is in `standards.lock`.
Before changing structure, styling, auth, logging, Docker or docs,
read the matching file in suite-standards/docs/.

**Stay current.** Before other work in this app, compare `standards.lock` with the current version
in suite-standards' `STANDARDS.md` (`git -C ~/repos/galaxy-standards pull` first). If this app is
behind, update it first, in its own commit. `make check` also warns when it is behind.

To update to a new standards version:
1. Read suite-standards/CHANGELOG.md from the locked version to the newest.
2. Apply each version's migration notes in order, oldest first.
3. Bump every shared package to the version in suite-standards' `STANDARDS.md` package table:
   `@jpkell/*` in `web/package.json`; the `*-v` tags in `pyproject.toml` (`[tool.uv.sources]` and
   `[tool.uv] override-dependencies`).
4. Refresh the lockfiles: `NODE_AUTH_TOKEN=$(gh auth token) npm install` in `web/`, `uv lock`.
5. Point `Makefile` and `.github/workflows/ci.yml` at the newest `conformance-v` tag; set the
   standards version in `app/cli.py` (`STANDARDS`) and `Dockerfile` (`suite.standards`).
6. Update `standards.lock`: `standards`, every `[packages]` version, and `checked` (today).
7. Run `make ci` and fix every failure, including conformance warnings.
8. Commit, push, and deploy by this app's own deployment method.
9. After deploying, check that `/health/ready` reports the new version in `standards`.

`standards.lock` is the one source of this app's standards version. `/health/ready` reads it from
`/srv/standards.lock`, so keep `COPY standards.lock /srv/standards.lock` in the `Dockerfile`; `unknown`
means it is missing. `STANDARDS` in `app/suite/cli.py` and the `suite.standards` label must match it
(`make check`, HEALTH-005). Never hard-code the version anywhere else.
