# Changelog

## Unreleased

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

The browser gate is still blocked by the shared controls' injected style sheets; proposed
ADR 0002 needs owner approval for nonce-protected sheets. CI needs the two read-only suite
secrets. Do not switch production or claim full compliance until those gates are closed.
