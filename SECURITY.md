# Security: ai-debate

Last reviewed: 2026-12-16. Suite migration target: 0.1.8. Production still runs the legacy
container until the owner approves the switchover in [the migration plan](docs/migration.md).

## Data and threat model

Debates, prompts, transcripts, private reasoning, compaction summaries and preferences are
**S2 personal** data, with **ASVS Level 2** as the verification target. Session tokens are S3.
The target Postgres database stores content under issuer `owner_sub`; suite session tokens
are sealed with `SESSION_SECRET_FILE`. Host disks must use LUKS and backups must be age-encrypted.

Threats include a signed-in person requesting someone else's transcript, injected Markdown,
forged browser writes, a stolen session and a compromised neighbouring container. Every data
route requires suite sign-in; hidden objects return 404. Markdown is sanitised by the shared
UI. Cookies are Secure, HttpOnly, SameSite=Lax, opaque and scoped to the host. Unsafe requests
need CSRF tokens and are throttled per person. No local password or registration route is
installed by the suite entry point.

## Exposure

| Port or route | Access |
|---|---|
| Current `0.0.0.0:8008` | Legacy deployment, pending approved switch |
| Target `127.0.0.1:42002` → container `8080` | nginx publishes `https://aidebate.jpk.sh` |
| `/health`, `/health/ready` | Public; no user data, secrets or private dependency hostnames |
| `/auth/*` | Suite OIDC and session flow; unsafe operations enforce CSRF |
| `/api/auth/sso/callback` | Compatibility alias to suite-auth's callback; same PKCE/state/nonce checks |
| `/api/v1/*` | Signed-in people; own objects only |
| `/api/v1/admin/*` | `admins` or `ai-debate-admin` issuer groups |
| `/`, SPA assets | Public assets; data still requires sign-in |
| Test Postgres `127.0.0.1:55402` | Disposable development database only |

Container hardening: UID/GID 10001, read-only root, dropped capabilities, no new privileges,
bounded memory/processes and a dedicated `10.89.2.0/24` network. Forwarded headers are trusted
only from its gateway, `10.89.2.1`. Run exactly one app worker; it owns the global debate lock.

## Secrets and model calls

File secrets: `database_url`, `database_url_migrate`, `oidc_client_secret`, `session_secret`,
`nats_creds` and `suite_ca`, managed by suite-secrets and mounted read-only. Production DB,
NATS and model connections use suite TLS. Rotate credentials yearly and after any leak.
Interactive model calls use the person's current access token through Turnstile, with S2
sensitivity and tracing. Prompt/response/hidden-thinking logging is off. No service token
fallback is installed. Readiness never wakes compute.

## Backups and reporting

Back up Postgres and all `/data` files. Do not back up `/tmp`, rebuilt `web/dist` or installed
packages. Keep the legacy SQLite volume and its `.secret_key` intact until the verified
migration, smoke test and off-site restore drill pass, then ask the owner before removal.
Migration reports contain IDs and hashes, not prompt content or secret values, and remain
outside git. Report vulnerabilities privately to the repository owner; do not post user data
or credentials in issues. See the migration plan for rollback and backup commands.

## Validation gates

`make ci` checks tests, lint, frontend, OpenAPI, browser CSP, dependencies and conformance.
GitHub Actions also scans git history and the image. Deployment additionally needs reviewed
image findings, real-issuer sign-in, data rehearsal, owner approval and the restore drill.

## Not backed up

`/tmp`, rebuilt `web/dist` assets and installed packages. User content and `/data` are included.


## Shared UI CSP

Use the standard response nonce through `@jpkell/ui` 0.1.3 and backend-common 0.1.5.
Select, dialog, menu and drawer style sheets carry the response nonce. No app-specific
CSP override is installed; other style elements, inline style attributes and scripts stay
blocked. The shared browser contract verifies the negative controls, and the app smoke
requires zero console/CSP errors. See ADR 0002 and Galaxy decision 39.
