"""
Purpose: FastAPI router exposing proxied openWeightGym chat models, debate presets, and endpoint health.
Role: router
Patterns: thin-router, structured-errors
Depends on: fastapi, app.errors, app.routers.auth, app.services.llm_client, app.services.prompt_builder
Exposes: router
Tests: tests/test_llm_client.py, tests/test_auth_and_roles.py, tests/test_oidc_sso.py
Invariants: Never returns raw API keys; requires authenticated session for model discovery.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.errors import UnauthorizedError, UpstreamLLMError
from app.routers.auth import CurrentSession
from app.services.prompt_builder import CONVICTION_LEVELS, STYLE_PRESETS

router = APIRouter(prefix="/api", tags=["models"])


@router.get("/health")
async def get_health(request: Request) -> dict[str, Any]:
    """Return service health and busy status (without exposing secrets or private debate IDs)."""
    settings = request.app.state.settings_repo.get_public_settings()
    manager = request.app.state.debate_manager
    return {
        "status": "ok",
        "owg_endpoint": f"{settings.api_protocol}://{settings.api_host}:{settings.api_port}",
        "api_key_configured": settings.api_key_configured,
        "busy": manager.active_debate_id is not None,
    }


@router.get("/models")
async def list_models(
    request: Request,
    session: CurrentSession,
) -> dict[str, Any]:
    """Proxy `/v1/models` from openWeightGym filtered to chat-capable models."""
    llm_client = request.app.state.llm_client
    oidc_service = request.app.state.oidc_service
    api_key_override = oidc_service.get_model_api_token(session)
    try:
        models = await llm_client.list_chat_models(api_key_override=api_key_override)
    except UpstreamLLMError as exc:
        if exc.upstream_status == 401 and api_key_override is not None:
            fresh = await oidc_service.ensure_fresh_session(session, force_refresh=True)
            if fresh is None:
                raise UnauthorizedError("Your SSO session has expired. Please sign in again.") from exc
            refreshed_key = oidc_service.get_model_api_token(fresh)
            models = await llm_client.list_chat_models(api_key_override=refreshed_key)
        else:
            raise
    return {
        "endpoint": llm_client.base_url,
        "models": [m.model_dump() for m in models],
    }


@router.get("/presets")
async def list_presets() -> dict[str, Any]:
    """Return built-in debate styles and conviction levels."""
    return {
        "styles": STYLE_PRESETS,
        "convictions": CONVICTION_LEVELS,
    }
