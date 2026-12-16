# 2. Use the shared UI's standard CSP integration

Status: **accepted**. Date: 2026-12-16. Supersedes the proposed app-specific exception.

## Context

The browser check found that shared Radix controls injected unnonced viewport and scroll-lock
style sheets. The owner asked for a central fix reusable by other apps, and approved extending
the shared implementation, template and browser contract. Galaxy decision 39 records that.

## Decision

Use suite-standards 0.1.8 and `@jpkell/ui` 0.1.3. Enable backend `style_nonce=True`, place the
per-response nonce placeholder in the csp-nonce meta tag, and call the shared
`configureStyleNonce()` helper before mounting React. Select's viewport and scroll-lock
sheets receive the same nonce through their supported APIs. Do not use a bundler global.

## Consequences

No app-specific CSP relaxation or `csp_extra` override is introduced. Untrusted style sheets,
style attributes and inline scripts remain blocked. The shared browser contract tests those
negative controls; ai-debate's own browser smoke must also pass with zero console/CSP errors.
The nonce is fresh per response and is never persisted in browser storage.
