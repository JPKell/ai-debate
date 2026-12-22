# ai-debate

ai-debate streams a conversation between two AI models through openWeightGym, with moderator
interjections, an optional action narrator and context compaction. You can pause, resume,
extend, fork and export debates while keeping each person's history and private thinking separate.

![The debate workspace in the suite's dark theme](docs/screenshot-dark.png)

## Run it locally

The app uses Python 3.13, uv, Node 24 and Docker for disposable Postgres tests.
Install the pinned dependencies with `uv sync --frozen` and `npm ci --prefix web`. The suite
packages are private: use read-only GitHub repository/package access as described in
`~/repos/galaxy-standards/docs/ci.md`; never put tokens in command arguments or files in git.

```sh
make test
npm --prefix web run build
make browser
```

The browser check runs the real backend and CSP with synthetic suite sessions, fake model
streams and an isolated database. It requires Chromium (`uv run playwright install chromium`).
It does not use production identities, model capacity or user content. To refresh the
committed documentation screenshots deliberately, use `UPDATE_SCREENSHOTS=1 make browser`.

For interactive development, configure file-backed secrets and an issuer client for your
HTTPS development hostname, then run `make dev` and `npm --prefix web run dev`. Proxy that
hostname to Vite on loopback port 5173; Vite proxies API/auth requests to backend port 8080.
Register `/auth/callback` on the development OIDC client. HTTPS is required for the
suite's Secure host-only session cookie. Run `uv run app migrate` against the development
Postgres database before opening the app.

## Configure it

[.env.example](.env.example) lists the suite environment variables. Load them into your
process environment; settings do not read a secret-bearing `.env` file. Credentials use
`*_FILE` variables and come from suite-secrets. No local registration or password store is
installed by `app.suite.main`.

The model endpoint is `SUITE_API_URL` (Turnstile); every model request uses the signed-in
person's token with S2 sensitivity. Nonsecret priority/node defaults use the
`AI_DEBATE_` prefix. Secrets and identity configuration are managed centrally; the admin
panel retains connection testing and global force-stop.

The suite provides theme, light/dark mode and density controls. The approved legacy mappings
are Obsidian → Steel dark, Daylight → Steel light, Midnight Neon → Galaxy dark, Warm Paper →
Paper light and Forest Terminal → Moss dark. The importer retains the original preference.

## Deploy it

Production runs from `/srv/suite/ai-debate/app` (a clone of `main`) since the 2026-12-22
switchover recorded in the [migration plan](docs/migration.md). To ship a change: `git pull`
there, then `NODE_AUTH_TOKEN="$(gh auth token)" GITHUB_TOKEN="$(gh auth token)" make deploy`
(backup, migrate, start, wait for readiness, tag `ai-debate:current`). Never pass
`--remove-orphans` to compose in that folder.

The target [compose.yaml](compose.yaml) binds `127.0.0.1:42002:8080`, uses a dedicated
`10.89.2.0/24` network, runs as UID 10001 and mounts `/srv/suite/ai-debate/{data,backup,certs}`.
nginx keeps `https://aidebate.jpk.sh`. The image uses digest-pinned Python 3.13 and Node 24
stages. Its entry point is `app.suite.main:app`, with one worker for the global debate lock.

Before a push, run `make ci`. GitHub Actions additionally scans git history and the image.
Set its read-only `SUITE_GIT_TOKEN` and `SUITE_NPM_TOKEN` through the standards repository's
`ops/github/set-ci-secrets.sh ai-debate` script. After a reviewed deployment, tag its image
`ai-debate:current` so the nightly backup job uses the deployed version.

## Backups and restore

The suite CLI provides `app backup <directory>`, `app restore <snapshot-directory>`,
`app migrate`, `app openapi` and `app move-v1 <old-db> <owner-map.json> <report.json>`.
Backup writes a Postgres 18 dump, `/data` archive and SHA-256 manifest. Restore verifies the
manifest first; run it only in maintenance mode with the migrate role. Host jobs encrypt
snapshots with age before copying them off-site. An off-site restore drill is a deployment
closeout gate that is still outstanding.

The legacy data is in `ai-debate_ai_debate_data`. Preserve the entire volume, including
`.secret_key`, the SQLite database and its backup. Never copy a live SQLite file directly:
use its backup API or stop the old app first. The importer opens the snapshot read-only,
requires verified owner mappings, refuses a nonempty destination and compares content hashes.
Its report and all snapshots stay outside git. The old container and image were removed at the
owner's request on 2026-12-22. The volume and the private snapshot in
`/srv/suite/ai-debate/legacy` are kept until the owner approves removing them.

## Docs

- [Migration plan, rehearsal and rollback](docs/migration.md)
- [Security and exposure](SECURITY.md)
- [API](docs/api/openapi.json) and [generated TypeScript client](web/src/api.ts)
- [Private objects, SSE and outbox contracts](docs/contracts.md)
- [Adoption decision](docs/adr/0001-adopt-suite-standards.md)
- [Light](docs/screenshot-light.png) and [mobile](docs/screenshot-mobile.png) screenshots
- [Changelog](CHANGELOG.md) and [agent rules](AGENTS.md)
- [Legacy architecture reference](IMPLEMENTATION_PLAN.md)

The original backend, templates and static files remain as parity/rollback references.
The copied project-dev tooling and its hooks are retired; use the Makefile checks.

## Owner

[JPKell](https://github.com/JPKell) · [repository](https://github.com/JPKell/ai-debate)
