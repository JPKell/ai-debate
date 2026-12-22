# Changelog

## 2.0.1 — 2026-12-22

- In production on the suite since 2026-12-22: `127.0.0.1:42002` behind the standard
  `suite-ai-debate` nginx site, with `/health` and `/health/ready`. The legacy SQLite app on
  8008, its container, image and data were removed after a verified move.
- Adopt suite-standards 0.1.9: `suite-auth` 0.1.3, `suite-backend-common` 0.1.7 (client
  certificate for Turnstile) and conformance 0.1.9; map `turnstile.suite.internal` in compose.
- Fix `PUBLIC_URL` to the registry host `aidebate.jpk.sh`.
- Use the suite's standard `/auth/callback`; the `/api/auth/sso/callback` alias is removed.

Migration notes: register `https://aidebate.jpk.sh/auth/callback` on the OIDC client.

## Before 2.0.1 (migration work)

- Rename the repository, checkout and application branding to `ai-debate`.
- Adopt agent guidance from galaxy-standards and prepare the 0.1.7 migration plan.
- Record the conformance baseline and adoption decision. Full compliance is pending.

Migration notes: update local paths and Git remotes to lowercase `ai-debate`. Keep the
existing Docker Compose project name `ai-debate` and volume `ai-debate_ai_debate_data`.
These changes do not migrate production data or change the public URL.

- Build the migration backend on installed suite-auth/backend-common packages, Postgres 18,
  async SQLAlchemy and a frozen Alembic revision. Preserve the registered issuer client/callback.
- Port debate orchestration, narrator and compaction to async repositories with owner checks,
  cursor history, transactional metadata events and model-output provenance.
- Add the React workspace on shared tokens/components, generated OpenAPI/client, per-user
  themes/density and preserved model, moderator, history, fork and export controls.
- Add a read-only SQLite importer with verified hashes, backup/restore CLI, hardened review
  image, CI scaffold and 68 passing Python tests. The original deployment stays intact.

The shared style-sheet issue is resolved by suite-standards 0.1.8 and `@jpkell/ui` 0.1.3.
The app uses the standard nonce integration with no CSP exceptions. Backend-common is
pinned to 0.1.5; the app browser smoke passes with zero console/CSP errors. CI secrets are
now configured. Production switchover still requires its separate approval and operational
checks in the migration plan.

- CI installs Postgres 18 backup tools to match the disposable test database and runtime image.
