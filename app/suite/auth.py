"""Delegate identity and model-token refresh to suite-auth; no app-owned passwords."""

from suite_auth import CurrentUser
from suite_auth.fastapi import user_token

CurrentSession = CurrentUser


def make_model_token_provider(request, _user):
    """Resolve the current session token at every model call, including background turns."""

    async def token():
        # Use the suite dependency directly so refresh stays serialized in its session store.
        provider = request.app.dependency_overrides.get(user_token)
        if provider is not None:
            return provider()
        if not request.headers.get("authorization", "").lower().startswith("bearer "):
            request.state.suite_session = await request.app.state.suite_auth.session(request)
        return await user_token(request)

    return token
