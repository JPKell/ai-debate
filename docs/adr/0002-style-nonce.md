# 2. Allow nonce-protected style sheets for suite controls

Status: **proposed; awaiting owner approval**. Date: 2026-12-15.

## Context

The real-CSP browser test found that the suite's Radix select/dialog controls inject two
style sheets through react-style-singleton. The default `style-src 'self'` blocks them.
Galaxy decision 37 requires an app-specific decision before a CSP exception is enabled.

## Proposed decision

Use `suite_common.create_app(..., style_nonce=True)` and place its per-request
`__CSP_NONCE__` placeholder in an index.html meta tag. Before rendering React, pass that nonce
to react-style-singleton through its supported `__webpack_nonce__` global. Only style sheets
bearing the unpredictable request nonce are permitted. Do not allow inline style attributes,
inline scripts, unsafe-eval or remote scripts.

## Consequences

The browser test must pass with zero CSP/console errors after the change. This is narrower
than Jot's approved style-attribute exception. Until approved, the production policy is
unchanged and the migration remains blocked at its frontend browser gate.
