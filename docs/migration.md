# Migrating ai-debate to suite-standards 0.1.9

Status: **switched over 2026-12-22; closeout in progress**. Owner approved 2026-12-15.
Production runs the suite app on `127.0.0.1:42002` (see [Switchover](#switchover-2026-12-22)). Follow `~/repos/galaxy-standards/docs/migrating.md` in order.
Source baseline: galaxy-standards commit `ff771539e47aa0c7633286b07daf988000542c6c`.

Keep every feature and behaviour, including streaming, moderator controls, narrator cadence,
compaction, forks, history, exports and thinking privacy. No redesign or unrelated features.

## Today

| Area | Observed state |
|---|---|
| Purpose | Two-model streaming debates with optional action narrator; S2 personal content, ASVS Level 2. |
| Repo | `JPKell/ai-debate`, checkout `~/repos/ai-debate`, previously `AI-Debate`; initial `main` commit `7ddabee`, clean before this work. |
| Runtime | Container `ai-debate`, healthy, image `ai-debate:latest`, image ID `sha256:2040a78b93409b9047f3430b2e24a8fd8b2208337823e16d582c682b35b52b48`, port `0.0.0.0:8008`. No native systemd unit found. |
| Storage | Named volume `ai-debate_ai_debate_data`, mounted at `/app/data`. `ai_debate.db` 409600 bytes, `ai_debate.db.bak` 409600 bytes, `.secret_key` 45 bytes. Secret content was not read. |
| Rows | `users` 1, `sessions` 5, `app_settings` 1, `custom_prompts` 0, `debates` 1, `messages` 0, `compactions` 0, `oidc_auth_states` 1. Counts are a planning snapshot; recapture at switchover. |
| Stack | Python 3.12 Docker base, FastAPI, sqlite3, Jinja templates, vanilla ES modules/CSS. Ranged pip requirements; no uv/npm lockfiles or CI. |
| Sign-in | Local accounts plus own OIDC/PKCE implementation, encrypted session tokens and API keys, local roles. Default callback `/api/auth/sso/callback`; configured callback must be checked without exposing credentials. |
| AI | OpenAI-compatible client through configured openWeightGym endpoint; per-user model tokens supported. Compaction and narrator use the same client. |
| nginx | `aidebate.jpk.sh` in `/etc/nginx/sites-available/default` and `tunnel`, both proxying to `127.0.0.1:8008`. |
| Target deployment | Registry assigns `127.0.0.1:42002:8080`, subnet `10.89.2.0/24`, gateway `10.89.2.1`; public URL stays `https://aidebate.jpk.sh`. |
| Validation | 38 tests pass; 38 indexed modules pass lint/header validation. Initial conformance: 14 errors, 3 warnings. See `docs/conformance-before.json`. |

The static checker misses some runtime gaps: it does not inspect the current vanilla UI's
CSS, local password hashing, ownership migration or live health response shape. Passing it
alone is not enough.

## Approach

1. After plan approval, save and push the reviewed app baseline, then create `suite-0.1.7`.
   Preserve the old deployment and snapshot; never commit data, credentials or secret files.
2. Use `templates/app` with Python 3.13, FastAPI, SQLAlchemy async, Postgres 18 and Alembic.
   Install the template's tagged `suite-auth`, `suite-backend-common`, `suite-schemas` and
   override pins. New dependencies and schema changes need owner approval per AGENTS.md.
3. Port domain services while retaining the global single-debate lock, startup recovery,
   pause/resume timers, compaction, role-flipped histories and private thinking boundaries.
   One app worker owns the global orchestration lock until a tested database lock replaces it.
4. Use suite-auth only. Map existing OIDC users by `(issuer, sub)`. Require an explicit owner
   mapping for every local-only user; never infer ownership from username or email. Keep the
   issuer client, and preserve its existing callback through a tested compatibility route
   or approve a coordinated callback registration change. End legacy sessions at cutover.
5. Move API routes under `/api/v1`, suite errors, cursor paging, generated OpenAPI and UTC
   timestamps. Preserve SSE events, partial-turn reconnect snapshots, exports and controls.
   Tests must cover sign-in and cross-owner 404 responses on every route.
6. Use React 19, strict TypeScript, Vite and Tailwind 4 with pinned suite UI/tokens/icons/auth
   packages. Match the existing controls, responsive panels and keyboard behaviour. Map the
   five legacy themes explicitly to suite themes with owner review; do not silently drop a
   theme or preference. Browser-test every view, streaming and narrator path under real CSP.
7. Extract built-in prompts to versioned prompt files. Route every model call through
   Turnstile with the person's token, request tracing and S2 sensitivity. Keep prompts,
   private thinking, credentials and responses out of logs. Readiness must never wake compute.
8. Add structured redacted logging, `/health` and `/health/ready`, transactional outbox and
   events readiness. App-owned debates, messages, compactions and custom prompts stay private;
   propose app-specific `debate.created/updated/deleted` events with metadata only. Finalise
   contracts before introducing a shared schema; no invented shared `debate` type upstream.
   No cross-app consumers or ToolLocker tools are needed by today's features.
9. Adopt digest-pinned template Docker stages, non-root UID 10001, hardened compose, file
   secrets, loopback port and trusted gateway. Configure `/srv/suite/ai-debate/{app,data,backup}`.
   Add backup/restore CLI, encrypted host backups and off-site restore drill.
10. Add template Makefile, CI, scans, tests, API/contracts/security docs and a real screenshot.
    Run `make ci` before every push; ask the owner to install read-only CI registry tokens.
    Write `standards.lock` only when conformance passes, with installed package versions.

## Data move

Implement and test `app move-v1 <snapshot-dir> <owner-map-file> <report-file>` before running
the commands below. This interface is planned, not available in the current app. It reads
SQLite read-only, refuses a nonempty destination, validates owners and runs in a transaction.
Rehearse on a copy against throwaway Postgres; never test migration against the live file.

| Old table or file | New destination and checks |
|---|---|
| `users` | Profile/preferences keyed by issuer `sub`; explicit local-user mapping. Preserve theme, thinking preference, activation and dates. Keep password hashes only in the secured old backup. |
| `debates` | UUIDv7 debate rows with `owner_sub`; preserve every config field, limits, timers, status, narrator cadence/context, timestamps and errors. Interrupted runs become paused, with the transition reported. |
| `messages` | Message rows linked through ID map; preserve sender, order, content, thinking, model/node IDs, token counts, timing, request IDs and finish reason. |
| `compactions` | Compaction rows; remap debate and through-message references, preserve summary, trigger, model and date. |
| `custom_prompts` | Owner-scoped prompt rows; preserve name, category, content and dates. |
| `app_settings` | Nonsecret runtime settings mapped to suite configuration; secret fields moved through suite-secrets hidden prompts, never reports or CLI arguments. Confirm legacy admin controls individually. |
| `sessions`, `oidc_auth_states` | Do not import live tokens, cookies, PKCE verifiers or nonce state. Report counts as intentionally expired; users sign in again. |
| `.secret_key` | Preserve privately with the old snapshot for rollback/decryption; never reuse as a suite session secret or put in a report. |
| `ai_debate.db.bak` | Retain intact in the secured archive; do not import both databases. |

Use deterministic canonical field serialisation (UTF-8 JSON with sorted keys) and SHA-256
before/after for each content item. Report per-table counts, old/new ID maps, owner maps,
foreign-key integrity and every intentional transformation. A missing owner, count mismatch
or hash mismatch aborts. Migration reports contain identifiers and hashes, not secret values
or raw user content, and stay outside git.

## Switchover runbook

These commands are for the approved, fully implemented migration branch. They must not be
run now. Prerequisites: green CI/browser tests, verified rehearsal, reviewed move report,
owner mapping and theme choices, issuer callback test, suite Postgres/NATS/certs/secrets
provisioned by the standard ops scripts, and owner approval to change nginx and switch over.

1. Clone the reviewed branch to `/srv/suite/ai-debate/app`; create `data` and `backup` owned
   by `10001:10001`. Build with the version/SHA tag and the standard template commands.
2. Pause any debate and wait for its last turn to persist. Preserve and stop the old app:

   ```sh
   docker tag ai-debate:latest ai-debate:pre-suite
   docker stop ai-debate
   docker rename ai-debate ai-debate-pre-suite
   sudo install -d -m 0700 /srv/suite/ai-debate/legacy
   sudo docker cp ai-debate-pre-suite:/app/data/. /srv/suite/ai-debate/legacy/
   sudo chmod -R go-rwx /srv/suite/ai-debate/legacy
   ```

3. Recount/hash the stopped snapshot. Run the tested move command through the new image
   with the legacy snapshot and reviewed owner-map mounted read-only; write the report to
   `/backup`. Final mount options and command are a gate: rehearse and record the exact
   invocation before approving switchover. Compare every count, hash and owner.
4. Start the new app in `/srv/suite/ai-debate/app`:

   ```sh
   docker compose up -d
   ./scripts/wait-ready.sh
   curl --fail http://127.0.0.1:42002/health
   curl --fail http://127.0.0.1:42002/health/ready
   ```

5. Back up both nginx site files. Change only the two aidebate upstreams to
   `127.0.0.1:42002`, run `sudo nginx -t`, then `sudo systemctl reload nginx`.
   Verify public sign-in, owner isolation, streaming, moderator, narrator, compaction, fork,
   export, preferences and mobile layout. Tag the reviewed new image `ai-debate:current`.
6. Check the outbox drains; run host backup and an off-site restore drill with the owner.
   Keep the old container, image, volume and snapshot until explicit removal approval.

Never use `--remove-orphans` or delete volumes during this move.

## Rollback

The `ai-debate-pre-suite` container and `ai-debate:latest`/`ai-debate:pre-suite` images were
removed at the owner's request on 2026-12-22, so a quick `docker start` rollback no longer
exists. The original volume `ai-debate_ai_debate_data` and the private snapshot in
`/srv/suite/ai-debate/legacy` remain. To go back, rebuild the legacy image from `7ddabee` (the commit
the removed image was built from; legacy `Dockerfile`/`docker-compose.yml`), stop the suite compose app, restore
`default.bak-ai-debate-20261221` and `tunnel.bak-ai-debate-20261221` in
`/etc/nginx/sites-available`, disable `suite-ai-debate`, validate/reload nginx, and start the
legacy app on the original volume. Validate `/api/health` and public sign-in.

After any new writes, stop and back up the new app first. Do not return to stale SQLite
silently. Reconcile the new writes through a tested reverse/export process or restore a
reviewed backup with the owner. Image rollback alone does not roll back database changes.

## Owner decisions and gates

- Approve this plan before the implementation stages (`docs/migrating.md`, step 1).
- Confirm the single user's OIDC ownership mapping, or provide a mapping if it is local-only.
  No user content or credential values are needed in chat.
- Approve how the five existing themes map onto suite theme controls.
- Callback: decided 2026-12-21, standard `/auth/callback`, registered before switchover.
- Approve new dependencies/schema changes before installation, and production switchover
  separately after rehearsal and CI pass.


## Implementation evidence (2026-12-15)

- Baseline `dedac77` was pushed to the renamed `JPKell/ai-debate` repository. Work is on
  `suite-0.1.7`; production still runs its original image and volume.
- New entry point: `app.suite.main:app`. Python 3.13, installed tagged suite packages,
  async Postgres repositories, frozen Alembic revision, suite-auth, API v1, outbox,
  versioned prompts, structured errors and generated OpenAPI/client are implemented.
- React workspace builds with the original model, narrator, moderation, compaction, fork,
  export and history controls. Theme mapping was separately approved by the owner.
- All 68 Python tests pass, including the actual Postgres backup/restore round trip and
  refusal of a tampered manifest. Python lint and TypeScript build pass; both Vitest
  streaming/reconnection tests pass.
- Private rehearsal used SQLite's backup API and a separate disposable Postgres database.
  Counts matched: users 1, debates 1, app_settings 1, messages/compactions/custom_prompts 0.
  Every imported content hash matched. Sessions and pending OIDC states intentionally expire.
  `/tmp/ai-debate-rehearsal/report.json` contains the detailed private report; it is not in git.
- A review image built successfully; Python/npm audits found no known vulnerabilities.
  Trivy found no fixable high/critical vulnerabilities in that review image.
- Browser smoke reached streaming/narrator, moderator, compaction, JSON export, theme
  persistence, reconnect and mobile drawers. It found blocked styles injected by the shared
  Radix controls. A per-request style nonce is prepared for owner review; no policy change
  has been enabled without the app-specific decision required by Galaxy decision 37.
- GitHub Actions has no suite secrets yet. The owner was asked to run
  `~/repos/galaxy-standards/ops/github/set-ci-secrets.sh ai-debate` through its hidden prompts.
- No server provisioning, nginx edit, production switchover, old-artifact removal or off-site
  restore drill has been performed.

The nonsecret live issuer metadata was checked: the registered callback was
`https://aidebate.jpk.sh/api/auth/sso/callback`. On 2026-12-21 the owner chose a coordinated
callback registration change instead of a compatibility route: the new app uses the suite's
standard `https://aidebate.jpk.sh/auth/callback`, like every other app, and the legacy alias is
removed. Register the new callback on the existing client (same client ID) before switchover;
keep the old one registered until rollback is no longer possible.

`make ci` was run before saving this work. It passes lint, all 68 Python tests, frontend
build and both Vitest tests, then stops at the real-CSP browser gate because of the shared
style sheets described in proposed ADR 0002. `make check` currently reports only the missing
`standards.lock`; it is deliberately withheld until the frontend policy decision and browser
check are complete. This is a work-in-progress branch, not a deployable compliance claim.


## Shared CSP resolution (2026-12-16)

The owner approved a central fix reusable by other apps (Galaxy decision 39). Standards
0.1.8 and `@jpkell/ui` 0.1.3 are released; backend-common is pinned to 0.1.5 and conformance
to 0.1.8. The original branch name `suite-0.1.7` is retained.

The helper reads the backend's fresh response nonce before React mounts. Select's viewport
and scroll-lock sheets use their supported nonce APIs. There is no bundler global,
`csp_extra`, unsafe-inline or app-specific policy exception. ADR 0002 supersedes the earlier
proposal. The shared desktop/mobile browser contract proves untrusted styles, style
attributes and scripts remain blocked; ai-debate's full browser smoke now also passes.

Both CI secret names were verified present. The current validation command is `make ci`;
standards.lock records the code baseline at 0.1.8 after conformance checks. Production
provisioning, switchover and the off-site restore drill remain separate operational gates.


## Validation after the shared release (2026-12-16)

`make ci` passes in full: Python lint/format, 68 Python tests, frontend build, 2 Vitest tests,
generated OpenAPI/client freshness, actual-CSP browser smoke, Python/npm audits and
conformance 0.1.8 (zero errors and zero warnings). The shared package's own browser contract
also passes desktop/mobile controls, nonce rotation and all three untrusted-code/style
negative controls. No app-specific CSP exception was used.

Source releases: `JPKell/galaxy-standards` tag `v0.1.8`, backend-common-v0.1.5,
conformance-v0.1.8; published npm package `@jpkell/ui@0.1.3`. Production still uses the
original image; operational switchover remains unperformed and requires separate approval.


GitHub CI initially caught a runner mismatch: its default pg_dump was 16 while the test
server is 18. The workflow now installs the Postgres 18 client and puts its binaries first
on PATH, matching the runtime image. The real backup/restore test is retained unchanged.

## Standards 0.1.9 (2026-12-21)

Pinned `suite-auth` 0.1.3 and `suite-backend-common` 0.1.7 (client certificate for Turnstile),
conformance 0.1.9; compose maps `turnstile.suite.internal`. `PUBLIC_URL` was corrected from
`ai-debate.jpk.sh` to the registry host `aidebate.jpk.sh`. The owner chose the standard
`/auth/callback`; the legacy `/api/auth/sso/callback` alias was removed. `make ci` passed in
full with zero conformance warnings.

## Switchover (2026-12-22)

- Provisioned with the standard ops scripts: Postgres database `ai_debate` (runtime and
  migrate roles, `10.89.2.0/24` only), NATS user `ai_debate`, step-ca certificate in
  `/srv/suite/ai-debate/certs` with renewal timer. Secrets are in suite-secrets
  (`apps/ai-debate.sops.yaml`; names only checked) and deployed to `/srv/suite/secrets/ai-debate`.
- Rehearsal on a backup-API copy into disposable Postgres matched every count and hash.
- With no running debate (one draft), the old container was stopped cleanly (empty WAL),
  renamed and its data copied to `/srv/suite/ai-debate/legacy` (root, 0700).
- `app move-v1` ran from image `ai-debate:0.3.0-5b336c3` with the snapshot mounted read-only.
  Counts matched: users 1, debates 1, app_settings 1, messages/compactions/custom_prompts 0;
  the debate's content hash matched; 5 sessions intentionally expired; the single OIDC user
  mapped by issuer and subject. Report: `/srv/suite/ai-debate/backup/move-report.json`.
- `/health/ready` reported database, models and events `ok`, standards 0.1.9. The image is
  tagged `ai-debate:current`.
- nginx: the aidebate blocks were removed from `default` and `tunnel` (backups
  `*.bak-ai-debate-20261221`) and `ops/nginx/install.sh ai-debate` installed
  `suite-ai-debate`. LAN, tunnel and public routes return 200; login uses
  `https://aidebate.jpk.sh/auth/callback`; the old callback returns 404.
- Old container and images removed on 2026-12-22 at the owner's request; the volume and
  snapshot are kept.

Still open: owner sign-in smoke test, manual run of the nightly backup, off-site restore drill,
and approval to delete the legacy volume and snapshot.
