"""The frozen migration, not just ORM create_all, must build the exact target schema."""

import asyncio
import os

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import text
from suite_common.db import Base


async def test_frozen_migration_matches_models_and_reverses(pg_repo, tmp_path, monkeypatch):
    secret = tmp_path / "db-url"
    secret.write_text(os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("DATABASE_URL_FILE", str(secret))
    monkeypatch.setenv("APP_NAME", "ai-debate")
    monkeypatch.setenv("PUBLIC_URL", "https://aidebate.test")
    monkeypatch.setenv("ENV", "test")
    engine = pg_repo.sessions.kw["bind"]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    async with engine.begin() as conn:
        diffs = await conn.run_sync(lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata))
    assert diffs == []
    await asyncio.to_thread(command.downgrade, Config("alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
