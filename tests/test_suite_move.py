"""A move preserves content and ownership or rolls back the whole import."""

import json
import sqlite3

import pytest
from sqlalchemy import func, select

from app.repositories.db import init_db
from app.repositories.debates_repo import DebatesRepository as LegacyRepo
from app.schemas import DebateCreate
from app.suite.models import Debate, Preferences
from app.suite.move import move


def snapshot(tmp_path, local=False):
    path = tmp_path / "ai_debate.db"
    init_db(path)
    with sqlite3.connect(path) as c:
        c.execute(
            "INSERT INTO users (id,username,password_hash,auth_provider,oidc_issuer,oidc_sub,theme,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                "old-person",
                "old-name",
                "not-a-real-password-hash",
                "local" if local else "oidc",
                "https://auth.jpk.sh",
                None if local else "stable-sub",
                "forest-terminal",
                "2026-01-01T00:00:00+00:00",
            ),
        )
    repo = LegacyRepo(path)
    d = repo.create_debate(DebateCreate(title="Keep me", scene_prompt="Private scene"), user_id="old-person")
    m = repo.add_message(d.id, sender="A", content="Argument with unicode: שלום", thinking="private thinking")
    repo.add_compaction(
        d.id, through_message_id=m.id, summary_text="summary", summarizer_model_id="test-model", trigger_reason="manual"
    )
    return path


async def test_move_preserves_content_hashes_and_owner(tmp_path, pg_repo):
    path = snapshot(tmp_path)
    before = path.read_bytes()
    report = await move(path, pg_repo.sessions, {}, tmp_path / "report.json")
    assert path.read_bytes() == before
    assert report["counts"]["debates"] == {"old": 1, "new": 1}
    assert report["counts"]["messages"] == {"old": 1, "new": 1}
    assert all(r["old_sha256"] == r["new_sha256"] for r in report["content"])
    d = (await pg_repo.list_debates(user_id="stable-sub"))[0]
    assert d.title == "Keep me"
    assert (await pg_repo.list_messages(d.id))[0].thinking == "private thinking"
    async with pg_repo.sessions() as s:
        p = (await s.scalars(select(Preferences))).one()
        assert p.owner_sub == "stable-sub" and p.theme == "moss" and p.mode == "dark"
        assert p.legacy_theme == "forest-terminal"
    text = json.dumps(report)
    assert "not-a-real-password-hash" not in text and "Private scene" not in text
    with pytest.raises(ValueError, match="empty"):
        await move(path, pg_repo.sessions, {}, tmp_path / "again.json")


async def test_move_requires_explicit_local_owner_mapping(tmp_path, pg_repo):
    path = snapshot(tmp_path, local=True)
    with pytest.raises(ValueError, match="owner mapping"):
        await move(path, pg_repo.sessions, {}, tmp_path / "report.json")
    async with pg_repo.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(Debate)) == 0
    assert not (tmp_path / "report.json").exists()
    report = await move(path, pg_repo.sessions, {"old-person": "verified-sub"}, tmp_path / "report.json")
    assert report["owners"] == {"old-person": "verified-sub"}
