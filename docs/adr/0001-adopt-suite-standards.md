# 1. Begin adopting suite-standards

Date: 2026-12-15

## Context

ai-debate has its own SQLite persistence, local accounts, OIDC implementation and vanilla
JavaScript UI. The owner requested the lowercase repo name and the start of a standards move.

## Decision

Use galaxy-standards 0.1.7 as the migration target, following its staged migration guide.
Prepare the plan before converting the backend, frontend or live deployment. Preserve all
debate features and verify all migrated content and ownership. Install shared packages
rather than copying their code. The canonical repo name is `ai-debate`.

## Consequences

The initial changes cover naming, agent instructions, documentation and conformance baseline.
The app remains on its current foundations until the plan is approved. A `standards.lock`
will record compliance only after the checks pass. Production switchover and removal of the
old deployment require owner approval. See [the migration plan](../migration.md).
