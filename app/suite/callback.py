"""Preserve the app's registered OIDC callback while suite-auth owns the entire flow."""


class LegacyCallback:
    """Rewrite only the legacy callback path; leave state, nonce, PKCE and issuer checks intact."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/api/auth/sso/callback":
            scope = {**scope, "path": "/auth/callback", "raw_path": b"/auth/callback"}
        await self.app(scope, receive, send)
