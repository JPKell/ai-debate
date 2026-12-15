"""Outbox events validate against the shared contract and contain no transcript text."""

from sqlalchemy import select
from suite_common.events import OutboxRow
from suite_common.testing import assert_no_secrets_logged
from suite_schemas import parse_event

from app.schemas import DebateCreate, DebateUpdate


async def test_debate_events_are_transactional_metadata(pg_repo):
    d = await pg_repo.create_debate(
        DebateCreate(title="Do not publish this", scene_prompt="private scene"), user_id="one"
    )
    await pg_repo.update_debate(d.id, DebateUpdate(title="Still private"), user_id="one")
    await pg_repo.delete_debate(d.id, user_id="one")
    async with pg_repo.sessions() as s:
        rows = (await s.scalars(select(OutboxRow).order_by(OutboxRow.created_at))).all()
        assert len(rows) == 3
        assert [parse_event(r.payload).type for r in rows] == ["debate.created", "debate.updated", "debate.deleted"]
        assert all(r.payload["data"] == {} and r.payload["sensitivity"] == "s2" for r in rows)
        assert all(r.payload["subject"]["id"] == d.id for r in rows)
        assert "private scene" not in str([r.payload for r in rows])


def test_suite_log_redaction():
    assert_no_secrets_logged()


async def test_model_outputs_keep_prompt_provenance(pg_repo):
    from app.suite.models import Message

    d = await pg_repo.create_debate(DebateCreate(), user_id="one")
    m = await pg_repo.add_message(
        d.id,
        sender="A",
        model_id="synthetic-model",
        content="output",
        request_id="request-one",
        response_id="completion-one",
    )
    async with pg_repo.sessions() as s:
        row = await s.get(Message, __import__("uuid").UUID(m.id))
        assert row.provenance["prompt_id"] == "debate-compose"
        assert row.provenance["prompt_version"] == "1.0.0"
        assert row.provenance["request_id"] == "request-one"
        assert row.provenance["response_id"] == "completion-one"
        assert row.provenance["settings"] == d.model_a_config.model_dump()


async def test_stream_completion_keeps_upstream_response_id():
    import httpx

    from app.schemas import ModelParticipantConfig
    from app.services.llm_client import OpenWeightGymClient

    chunks = 'data: {"id":"completion-test","choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    client = OpenWeightGymClient(
        base_url="https://fake.test",
        api_key="synthetic",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=chunks)
        ),
    )
    try:
        events = [
            event
            async for event in client.stream_chat_completion(
                participant=ModelParticipantConfig(model_id="synthetic-model"), messages=[]
            )
        ]
        assert events[-1].meta["response_id"] == "completion-test"
    finally:
        await client.aclose()
