"""Authenticated suite APIs for models, presets, preferences, prompts and admin controls."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from suite_auth import CurrentUser, UserToken
from suite_common import Forbidden, SuiteError
from suite_common.pagination import decode_cursor, encode_cursor

from app.schemas import CustomPromptCreate, CustomPromptUpdate, DebateCreate, ModelInfo
from app.suite.prompt_builder import CONVICTION_LEVELS, STYLE_PRESETS

from .rate_limit import rate_limit


class ModelsOut(BaseModel):
    models: list[ModelInfo]


class PreferencesPatch(BaseModel):
    theme: (
        Literal[
            "hearth",
            "ember",
            "sandstone",
            "moss",
            "sage",
            "tide",
            "harbour",
            "dusk",
            "heather",
            "rosewood",
            "galaxy",
            "paper",
            "graphite",
            "slate",
            "ash",
            "steel",
        ]
        | None
    ) = None
    mode: Literal["system", "light", "dark"] | None = None
    density: Literal["comfortable", "compact"] | None = None
    show_thinking_default: bool | None = None


router = APIRouter(prefix="/api/v1", tags=["workspace"], dependencies=[Depends(rate_limit)])


def paginate(rows, limit, cursor):
    """Page UUIDv7-ordered records without exposing another owner's rows."""
    total = len(rows)
    if cursor:
        decoded = decode_cursor(cursor)
        if not isinstance(decoded, dict):
            raise SuiteError("bad_request")
        after = decoded.get("id")
        if not isinstance(after, str):
            raise SuiteError("bad_request")
        rows = [r for r in rows if r.id < after]
    more = len(rows) > limit
    items = rows[:limit]
    return {
        "items": [r.model_dump(mode="json") for r in items],
        "total": total,
        "next_cursor": encode_cursor({"id": items[-1].id}) if more else None,
    }


@router.get("/models", response_model=ModelsOut, operation_id="listModels")
async def models(request: Request, user: CurrentUser, token: UserToken):
    rows = await request.app.state.llm_client.list_chat_models(api_key_override=token)
    return {"models": [r.model_dump() for r in rows]}


@router.get("/presets")
async def presets(user: CurrentUser):
    return {"styles": STYLE_PRESETS, "convictions": CONVICTION_LEVELS}


@router.get("/preferences")
async def preferences(request: Request, user: CurrentUser):
    return await request.app.state.prompts_repo.preferences(user.sub)


@router.patch("/preferences")
async def update_preferences(request: Request, user: CurrentUser, body: PreferencesPatch):
    return await request.app.state.prompts_repo.preferences(user.sub, body)


@router.get("/prompts")
async def prompts(request: Request, user: CurrentUser, limit: int = Query(50, ge=1, le=200), cursor: str | None = None):
    return paginate(await request.app.state.prompts_repo.list_prompts(user.sub), limit, cursor)


@router.post("/prompts", status_code=201)
async def create_prompt(request: Request, user: CurrentUser, body: CustomPromptCreate):
    return await request.app.state.prompts_repo.create_prompt(user.sub, body)


@router.patch("/prompts/{prompt_id}")
async def update_prompt(request: Request, user: CurrentUser, prompt_id: str, body: CustomPromptUpdate):
    return await request.app.state.prompts_repo.update_prompt(user.sub, prompt_id, body)


@router.delete("/prompts/{prompt_id}", status_code=204)
async def delete_prompt(request: Request, user: CurrentUser, prompt_id: str):
    await request.app.state.prompts_repo.delete_prompt(user.sub, prompt_id)


def admin(user, request):
    if not user.is_admin(request.app.state.settings.app_name):
        raise Forbidden()


@router.get("/admin/status")
async def admin_status(request: Request, user: CurrentUser):
    admin(user, request)
    return {"busy": request.app.state.debate_manager.active_debate_id is not None}


@router.post("/admin/force-stop")
async def force_stop(request: Request, user: CurrentUser):
    admin(user, request)
    return {"stopped": await request.app.state.debate_manager.force_stop_active()}


@router.get("/admin/settings")
async def admin_settings(request: Request, user: CurrentUser):
    admin(user, request)
    s = request.app.state.settings
    return {
        "suite_application": s.app_name,
        "default_priority": s.default_priority,
        "default_sensitivity": "s2",
        "default_node": s.default_node,
        "identity_managed_by": "auth.jpk.sh",
        "secrets_managed_by": "suite-secrets",
    }


@router.post("/admin/test-connection")
async def test_connection(request: Request, user: CurrentUser, token: UserToken):
    admin(user, request)
    rows = await request.app.state.llm_client.list_chat_models(api_key_override=token)
    return {"ok": True, "models": len(rows)}


@router.post("/preview")
async def preview_prompt(user: CurrentUser, body: DebateCreate):
    """Compose the exact prompts locally; never call a model or persist the draft."""
    from datetime import UTC, datetime

    from app.schemas import DebateRecord
    from app.suite.prompt_builder import compose_narrator_system_prompt, compose_system_prompt

    d = DebateRecord(
        **body.model_dump(),
        id="preview",
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    )
    return {
        "A": compose_system_prompt(
            participant=d.model_a_config,
            opponent_label=d.model_b_config.effective_label("Model B"),
            scene_prompt=d.scene_prompt,
            narrator_enabled=d.narrator_enabled,
            narrator_label=d.narrator_config.effective_label(),
        ),
        "B": compose_system_prompt(
            participant=d.model_b_config,
            opponent_label=d.model_a_config.effective_label("Model A"),
            scene_prompt=d.scene_prompt,
            narrator_enabled=d.narrator_enabled,
            narrator_label=d.narrator_config.effective_label(),
        ),
        "narrator": compose_narrator_system_prompt(d),
    }
