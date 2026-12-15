# Agent rules for ai-debate

Adapted from `~/repos/galaxy-standards/AGENTS.md` and its app template.

- This repo runs ai-debate (FastAPI, SQLite, vanilla JS/CSS). Preserve every feature during migration.
- Changes upstream to a standard or shared package need: the doc or code change, a version bump, a
  `CHANGELOG.md` entry with migration notes, and passing tests (`make test`).
- Never remove anything without the deprecation window in `~/repos/galaxy-standards/docs/versioning.md`.
- Decisions are recorded in `~/repos/galaxy-standards/audit/decisions.md`; do not contradict one without a new decision
  from the owner.
- Install shared packages at pinned versions; do not copy their code. The target UI uses
  tokens as the only source of colour, size and font.
- Writing: plain words, sentence case, say what to do.

## Commands and layout

- `app/`: routers, repositories, services, templates and static assets.
- `tests/`: deterministic pytest tests with temporary data and mocked network calls.
- `.agents/`: existing Tool-First Development tooling, retained until its replacement is ready.
- Setup: `.agents/plugins/dev-tools/setup.sh`.
- Use MCP `repo_map` before broad reads, `get_conventions` for the area,
  `find_similar` before new modules, and `lookup_symbol` before editing symbols.
- Write tests first. Keep valid module headers and document function purpose, parameters,
  returns and side effects. Follow `.agents/RULES.md` while the current tooling is in use.
- Validate with MCP `run_tests`, `lint_and_headers`, then `reindex` and `index_status`.
- Do not edit `.agents/state/`, skip tests, hard-code secrets/model IDs or rewrite unrelated code.
- Ask before new third-party dependencies, database schema changes or shared interface changes.
- Do not read secret values. Inventory names only. Keep production data out of git.

## Suite standards

Read `~/repos/galaxy-standards/docs/migrating.md` before continuing the migration.
The plan is `docs/migration.md` (also `~/repos/galaxy-standards/audit/migrate-ai-debate.md`).
Step 1 needs owner approval before the backend/frontend conversion begins.
The target is 0.1.7; this app does not yet meet it. Do not add a passing `standards.lock`
until conformance passes. Record gaps honestly; do not suppress them with blanket exceptions.

Before changing structure, styling, auth, logging, Docker or docs, read the matching file in
`~/repos/galaxy-standards/docs/`. Keep the live container, image and data until the owner
approves removal after an off-site restore drill. Ask before switchover or nginx changes.
Run `make ci` before pushing once the template CI is installed.

To update to a new standards version after adoption:
1. Read galaxy-standards/CHANGELOG.md from the locked version to the target.
2. Apply each version's migration notes in order.
3. Bump the shared packages to the target versions.
4. Run the conformance check and fix every failure.
5. Update standards.lock.
