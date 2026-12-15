"""
Purpose: End-to-end tests for DebateManager orchestration, global single-debate lock, moderator interjection, fork, and export.
Role: test
Patterns: contract-first-test, service-layer, repository-pattern, streaming-pipeline
Depends on: app.repositories.db, app.repositories.debates_repo, app.services.llm_client, app.services.debate_manager, app.schemas, httpx
Exposes: test_end_to_end_two_model_debate_and_limits, test_global_single_debate_lock_conflict, test_fork_swap_sides_and_moderator_interjection, test_pause_resume_continue_and_mid_debate_reconnect_snapshot, test_cross_user_409_redaction_and_export_filters, test_upstream_404_and_503_turnstile_handling, test_narrator_every_turn_every_n_and_random_cadence, test_validation_error_returns_structured_human_readable_message
Tests: tests/test_debate_flow.py
Invariants: Uses isolated temporary SQLite databases and mocked openWeightGym SSE responses.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.errors import DebateBusyError
from app.schemas import DebateCreate, ModelParticipantConfig
from app.services.llm_client import OpenWeightGymClient
from app.suite.manager import DebateManager


def _sse_response(model_name: str, reply: str, thinking: str = "") -> httpx.Response:
    chunks: list[str] = []
    if thinking:
        chunks.append(
            f"data: {json.dumps({'choices': [{'delta': {'reasoning_content': thinking}, 'finish_reason': None}]})}\n\n"
        )
    chunks.append(
        f"data: {json.dumps({'choices': [{'delta': {'content': reply}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 50, 'completion_tokens': 15}})}\n\n"
    )
    chunks.append("data: [DONE]\n\n")
    return httpx.Response(
        200,
        headers={
            "Content-Type": "text/event-stream",
            "X-Request-ID": f"req-{model_name}",
            "X-LoadCoach-Context-Tokens": "16384",
            "X-LoadCoach-Answered": model_name,
            "X-LoadCoach-Node": "mock-gpu",
        },
        content="".join(chunks).encode(),
    )


@pytest.mark.asyncio
async def test_end_to_end_two_model_debate_and_limits(tmp_path: Path, pg_repo) -> None:
    repo = pg_repo

    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "id": "model-alpha",
                            "owned_by": "loadcoach",
                            "capabilities": {"chat": True, "streaming": True},
                        },
                        {
                            "id": "model-beta",
                            "owned_by": "loadcoach",
                            "capabilities": {"chat": True, "streaming": True},
                        },
                    ],
                },
            )
        body = json.loads(request.content.decode())
        model = body["model"]
        seen_models.append(model)
        return _sse_response(
            model,
            reply=f"Argument from {model} (turn {len(seen_models)}).",
            thinking=f"Private reasoning by {model}",
        )

    client = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    manager = DebateManager(repo=repo, llm_client=client)

    debate = await repo.create_debate(
        DebateCreate(
            title="AI Governance",
            scene_prompt="Should frontier AI weights be open?",
            first_speaker="A",
            turn_limit=4,
            model_a_config=ModelParticipantConfig(model_id="model-alpha", label="Open Advocate"),
            model_b_config=ModelParticipantConfig(model_id="model-beta", label="Safety Hawk"),
        ),
        user_id="engine-person",
    )

    await manager.start_debate(debate.id)
    await manager.wait_for_idle(timeout=5.0)
    await client.aclose()

    updated = await repo.get_debate(debate.id)
    assert updated is not None
    assert updated.status == "limit_reached"
    assert updated.model_a_ctx_loaded == 16384
    assert updated.model_b_ctx_loaded == 16384
    assert seen_models == ["model-alpha", "model-beta", "model-alpha", "model-beta"]

    msgs = await repo.list_messages(debate.id)
    assert len(msgs) == 4
    assert [m.sender for m in msgs] == ["A", "B", "A", "B"]
    assert msgs[0].thinking == "Private reasoning by model-alpha"
    assert msgs[0].answered_node == "mock-gpu"


@pytest.mark.asyncio
async def test_global_single_debate_lock_conflict(tmp_path: Path, pg_repo) -> None:
    repo = pg_repo
    release_event = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": []})
        await release_event.wait()
        body = json.loads(request.content.decode())
        return _sse_response(body["model"], reply="Done")

    client = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    manager = DebateManager(repo=repo, llm_client=client)

    d1 = await repo.create_debate(
        DebateCreate(
            title="Debate 1",
            scene_prompt="Topic 1",
            turn_limit=1,
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )
    d2 = await repo.create_debate(
        DebateCreate(
            title="Debate 2",
            scene_prompt="Topic 2",
            turn_limit=1,
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )

    await manager.start_debate(d1.id)
    with pytest.raises(DebateBusyError):
        await manager.start_debate(d2.id)

    release_event.set()
    await manager.wait_for_idle(timeout=5.0)
    await client.aclose()


@pytest.mark.asyncio
async def test_fork_swap_sides_and_moderator_interjection(tmp_path: Path, pg_repo) -> None:
    repo = pg_repo
    client = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"data": []})),
    )
    manager = DebateManager(repo=repo, llm_client=client)

    orig = await repo.create_debate(
        DebateCreate(
            title="Original",
            scene_prompt="Cats vs Dogs",
            model_a_config=ModelParticipantConfig(
                model_id="m-a",
                side="Cats win",
                seed=42,
                system_prompt_override="Custom override A",
            ),
            model_b_config=ModelParticipantConfig(model_id="m-b", side="Dogs win", seed=99),
        ),
        user_id="engine-person",
    )
    mod_msg = await manager.interject(orig.id, "Consider apartments.")
    assert mod_msg is not None
    assert mod_msg.sender == "moderator"

    copied = await repo.fork_debate(orig.id, swap_sides=False)
    assert copied.id != orig.id
    assert copied.status == "draft"
    assert copied.model_a_config.side == "Cats win"
    assert copied.model_b_config.side == "Dogs win"
    assert copied.model_a_config.seed == 42
    assert copied.model_a_config.system_prompt_override == "Custom override A"

    forked = await repo.fork_debate(orig.id, swap_sides=True)
    assert forked.id != orig.id
    assert forked.status == "draft"
    assert forked.model_a_config.side == "Dogs win"
    assert forked.model_b_config.side == "Cats win"
    assert forked.model_a_config.seed == 42
    await client.aclose()


@pytest.mark.asyncio
async def test_pause_resume_continue_and_mid_debate_reconnect_snapshot(tmp_path: Path, pg_repo) -> None:
    repo = pg_repo

    turn_started = asyncio.Event()
    allow_finish = asyncio.Event()

    async def stream_gen():
        yield (
            f"data: {json.dumps({'choices': [{'delta': {'reasoning_content': 'Halfway thought'}, 'finish_reason': None}]})}\n\n"
        ).encode()
        yield (
            f"data: {json.dumps({'choices': [{'delta': {'content': 'Partial answer '}, 'finish_reason': None}]})}\n\n"
        ).encode()
        turn_started.set()
        await allow_finish.wait()
        yield (
            f"data: {json.dumps({'choices': [{'delta': {'content': 'complete.'}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 30, 'completion_tokens': 10}})}\n\n"
            "data: [DONE]\n\n"
        ).encode()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": []})
        if not turn_started.is_set():
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=httpx.AsyncByteStream.__subclasses__()[0]() if False else _AsyncIterStream(stream_gen()),
            )
        body = json.loads(request.content.decode())
        return _sse_response(body["model"], reply="Continued reply.")

    client = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    manager = DebateManager(repo=repo, llm_client=client)

    debate = await repo.create_debate(
        DebateCreate(
            title="Reconnect Test",
            scene_prompt="Topic",
            turn_limit=1,
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )

    await manager.start_debate(debate.id)
    await asyncio.wait_for(turn_started.wait(), timeout=3.0)
    await asyncio.sleep(0.05)

    # Mid-debate reconnect snapshot captures buffered thinking & partial content
    snap = manager.get_active_turn(debate.id)
    assert snap is not None
    assert snap.thinking == "Halfway thought"
    assert snap.content == "Partial answer "

    allow_finish.set()
    await manager.wait_for_idle(timeout=5.0)
    assert (await repo.require_debate(debate.id)).status == "limit_reached"

    # Continue by +1 turn
    from app.schemas import ContinueRequest

    await manager.continue_debate(debate.id, ContinueRequest(add_turns=1))
    await manager.wait_for_idle(timeout=5.0)
    assert (await repo.require_debate(debate.id)).status == "limit_reached"
    assert len(await repo.list_messages(debate.id)) == 2
    await client.aclose()


class _AsyncIterStream(httpx.AsyncByteStream):
    def __init__(self, aiter):
        self._aiter = aiter

    async def __aiter__(self):
        async for chunk in self._aiter:
            yield chunk

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_upstream_404_and_503_turnstile_handling(tmp_path: Path, pg_repo) -> None:
    repo = pg_repo
    refreshed_models = {"count": 0}

    def handler_404(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            refreshed_models["count"] += 1
            return httpx.Response(200, json={"object": "list", "data": []})
        return httpx.Response(
            404,
            json={"error": {"code": "model_not_found", "message": "Model missing."}},
        )

    client_404 = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler_404),
    )
    mgr_404 = DebateManager(repo=repo, llm_client=client_404)
    d1 = await repo.create_debate(
        DebateCreate(
            title="404 Test",
            model_a_config=ModelParticipantConfig(model_id="gone-model"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )
    await mgr_404.start_debate(d1.id)
    await mgr_404.wait_for_idle(timeout=5.0)
    await client_404.aclose()
    assert refreshed_models["count"] == 1
    assert (await repo.require_debate(d1.id)).status == "paused"

    def handler_503(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            headers={"X-Turnstile": "compute-off", "Retry-After": "15"},
            json={"error": {"message": "Node offline."}},
        )

    client_503 = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler_503),
    )
    mgr_503 = DebateManager(repo=repo, llm_client=client_503)
    d2 = await repo.create_debate(
        DebateCreate(
            title="503 Test",
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )
    await mgr_503.start_debate(d2.id)
    await mgr_503.wait_for_idle(timeout=5.0)
    await client_503.aclose()
    d2_after = await repo.require_debate(d2.id)
    assert d2_after.status == "paused"
    assert d2_after.last_error is not None
    assert "15s" in d2_after.last_error
    assert "compute-off" in d2_after.last_error


@pytest.mark.asyncio
async def test_narrator_every_turn_every_n_and_random_cadence(
    tmp_path: Path,
    pg_repo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas import NarratorConfig

    repo = pg_repo

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": []})
        body = json.loads(request.content.decode())
        model = body["model"]
        return _sse_response(model, reply=f"Line from {model}.")

    client = OpenWeightGymClient(
        base_url="http://mock-owg:8442",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    manager = DebateManager(repo=repo, llm_client=client)

    # 1. every_turn cadence: turn_limit=3 debater turns -> A, narrator, B, narrator, A, narrator
    d_every = await repo.create_debate(
        DebateCreate(
            title="Every Turn Narration",
            scene_prompt="Roleplay duel",
            first_speaker="A",
            turn_limit=3,
            narrator_enabled=True,
            narrator_config=NarratorConfig(model_id="m-narrator", label="Action Narrator"),
            narrator_cadence_mode="every_turn",
            narrator_cadence_n=1,
            model_a_config=ModelParticipantConfig(model_id="m-a", dialogue_only=True, no_thoughts_as_actions=True),
            model_b_config=ModelParticipantConfig(model_id="m-b", dialogue_only=True, no_thoughts_as_actions=True),
        ),
        user_id="engine-person",
    )
    await manager.start_debate(d_every.id)
    await manager.wait_for_idle(timeout=5.0)
    assert (await repo.require_debate(d_every.id)).status == "limit_reached"
    assert [m.sender for m in (await repo.list_messages(d_every.id))] == [
        "A",
        "narrator",
        "B",
        "narrator",
        "A",
        "narrator",
    ]

    # 2. every_n (n=2): A, B, narrator, A, B, narrator
    d_every2 = await repo.create_debate(
        DebateCreate(
            title="Every 2 Turns Narration",
            scene_prompt="Roleplay duel",
            first_speaker="A",
            turn_limit=4,
            narrator_enabled=True,
            narrator_config=NarratorConfig(model_id="m-narrator"),
            narrator_cadence_mode="every_n",
            narrator_cadence_n=2,
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )
    await manager.start_debate(d_every2.id)
    await manager.wait_for_idle(timeout=5.0)
    assert [m.sender for m in (await repo.list_messages(d_every2.id))] == [
        "A",
        "B",
        "narrator",
        "A",
        "B",
        "narrator",
    ]

    # 3. random_1_to_n (n=3): deterministic sequence of rolls [2, 1, 3]
    rolls = iter([2, 1, 3])
    monkeypatch.setattr("app.services.debate_manager.random.randint", lambda lo, hi: next(rolls))

    d_rand = await repo.create_debate(
        DebateCreate(
            title="Random Cadence Narration",
            scene_prompt="Roleplay duel",
            first_speaker="A",
            turn_limit=4,
            narrator_enabled=True,
            narrator_config=NarratorConfig(model_id="m-narrator"),
            narrator_cadence_mode="random_1_to_n",
            narrator_cadence_n=3,
            model_a_config=ModelParticipantConfig(model_id="m-a"),
            model_b_config=ModelParticipantConfig(model_id="m-b"),
        ),
        user_id="engine-person",
    )
    await manager.start_debate(d_rand.id)
    await manager.wait_for_idle(timeout=5.0)
    # Roll 1 = 2 -> A, B, narrator; Roll 2 = 1 -> A, narrator; Roll 3 = 3 -> B (limit=4 reached before next narration)
    assert [m.sender for m in (await repo.list_messages(d_rand.id))] == [
        "A",
        "B",
        "narrator",
        "A",
        "narrator",
        "B",
    ]

    # Fork preserves narrator settings & roleplay toggles
    forked = await repo.fork_debate(d_every.id, swap_sides=False)
    assert forked.narrator_enabled is True
    assert forked.narrator_config.model_id == "m-narrator"
    assert forked.narrator_cadence_mode == "every_turn"
    assert forked.model_a_config.dialogue_only is True
    assert forked.model_a_config.no_thoughts_as_actions is True
    await client.aclose()
