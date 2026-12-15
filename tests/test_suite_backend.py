"""Contracts for the Postgres/SSO backend, independent of legacy app tests."""

import asyncio
import os
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from suite_auth import SuiteUser
from suite_auth.fastapi import current_user, user_token
from suite_common.db import Base

from app.suite.main import build
from app.suite.settings import Settings


@pytest.fixture
def suite_client(tmp_path, monkeypatch):
    """Boot a throwaway Postgres app with explicit mock users and model tokens."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("Run make test: TEST_DATABASE_URL must point at throwaway Postgres")
    for key in ("DATABASE_URL", "SESSION_SECRET", "OIDC_CLIENT_SECRET", "SERVICE_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    secret = tmp_path / "session"
    secret.write_text("test-only-" * 5)
    settings = Settings(
        app_name="ai-debate",
        public_url="https://aidebate.test",
        env="test",
        oidc_client_id="ai-debate",
        session_secret_file=secret,
        data_dir=tmp_path,
    )
    engine = create_async_engine(url, poolclass=NullPool)

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(init())
    app = build(settings, engine)
    who = {"sub": "person-one", "groups": []}
    app.dependency_overrides[current_user] = lambda: SuiteUser(**who)
    app.dependency_overrides[user_token] = lambda: "test-person-model-token"
    with TestClient(app, base_url="https://aidebate.test") as client:
        client.who = who
        client.raw_app = build(settings, engine)
        yield client


def test_suite_health_and_no_registration(suite_client):
    assert suite_client.get("/health").json() == {"status": "ok"}
    ready = suite_client.get("/health/ready").json()
    assert ready["checks"]["database"]["status"] == "ok"
    assert ready["service"] == "ai-debate"
    assert "/api/auth/register" not in suite_client.app.openapi()["paths"]
    assert suite_client.post("/api/auth/register", json={}).status_code in (404, 405)


def test_suite_all_routes_require_sign_in(suite_client):
    with TestClient(suite_client.raw_app, base_url="https://aidebate.test") as raw:
        count = 0
        for path, methods in raw.app.openapi()["paths"].items():
            if not path.startswith("/api/v1/") or path.endswith(("openapi.json", "/docs")):
                continue
            for method in methods:
                if method not in {"get", "post", "patch", "delete", "put"}:
                    continue
                response = raw.request(
                    method.upper(), re.sub(r"\{[^}]+\}", "0193b7e0-0000-7000-8000-000000000001", path)
                )
                assert response.status_code == 401, (method, path, response.text)
                assert response.json()["error"]["code"] == "unauthenticated"
                count += 1
        assert count >= 15


def test_suite_debate_ownership_pagination_and_fork(suite_client):
    c = suite_client
    created = [c.post("/api/v1/debates", json={"title": f"Debate {i}"}) for i in range(3)]
    assert all(r.status_code == 201 for r in created), [r.text for r in created]
    ids = [r.json()["id"] for r in created]
    from uuid import UUID

    assert all(UUID(i).version == 7 for i in ids)
    page = c.get("/api/v1/debates?limit=2").json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = c.get("/api/v1/debates", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None
    fork = c.post(f"/api/v1/debates/{ids[0]}/fork", json={"swap_sides": True})
    assert fork.status_code == 201
    c.who["sub"] = "person-two"
    for method, suffix, body in [
        ("get", "", None),
        ("patch", "", {"title": "stolen"}),
        ("delete", "", None),
        ("get", "/export", None),
        ("post", "/interject", {"content": "stolen"}),
        ("post", "/fork", {}),
    ]:
        r = c.request(method, f"/api/v1/debates/{ids[0]}{suffix}", json=body)
        assert r.status_code == 404, (method, suffix, r.text)
        assert r.json()["error"]["code"] == "not_found"
    assert c.get("/api/v1/debates").json()["items"] == []


def test_suite_prompts_and_preferences_are_owned(suite_client):
    c = suite_client
    p = c.post("/api/v1/prompts", json={"name": "one", "content": "private prompt"})
    assert p.status_code == 201, p.text
    assert c.patch("/api/v1/preferences", json={"theme": "moss", "show_thinking_default": False}).status_code == 200
    assert c.get("/api/v1/preferences").json()["theme"] == "moss"
    c.who["sub"] = "person-two"
    assert c.get("/api/v1/prompts").json()["items"] == []
    assert c.delete("/api/v1/prompts/" + p.json()["id"]).status_code == 404
    assert c.get("/api/v1/preferences").json()["theme"] != "moss"
    assert c.post("/api/v1/admin/force-stop").status_code == 403


def test_suite_prompt_preview_is_exact_and_private(suite_client):
    from app.schemas import DebateCreate
    from app.suite.prompt_builder import compose_system_prompt

    payload = DebateCreate(scene_prompt="A private scene")
    response = suite_client.post("/api/v1/preview", json=payload.model_dump())
    assert response.status_code == 200
    assert response.json()["A"] == compose_system_prompt(
        participant=payload.model_a_config,
        opponent_label="Model B",
        scene_prompt=payload.scene_prompt,
        narrator_enabled=False,
        narrator_label="Narrator",
    )


def test_suite_malformed_cursor_is_a_client_error(suite_client):
    for cursor in ("not-a-cursor", "W10", "e30"):
        assert suite_client.get("/api/v1/debates", params={"cursor": cursor}).status_code == 400
