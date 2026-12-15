"""Backup/restore round trips through Postgres 18, including user files and integrity checks."""

import asyncio
import os

import pytest

from app.schemas import DebateCreate
from app.suite import cli
from app.suite.settings import Settings


async def test_backup_restore_and_manifest_integrity(pg_repo, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "kept.txt").write_text("retained user file")
    secret = tmp_path / "db-url"
    secret.write_text(os.environ["TEST_DATABASE_URL"])
    for k, v in {
        "APP_NAME": "ai-debate",
        "PUBLIC_URL": "https://aidebate.test",
        "ENV": "test",
        "DATABASE_URL_FILE": str(secret),
    }.items():
        monkeypatch.setenv(k, v)
    settings = Settings(data_dir=data)
    monkeypatch.setattr(cli, "Settings", lambda **kw: settings)
    d = await pg_repo.create_debate(DebateCreate(title="Before backup"), user_id="one")
    snapshot = await asyncio.to_thread(cli.backup, tmp_path / "backup")
    await pg_repo.delete_debate(d.id, user_id="one")
    (data / "kept.txt").write_text("changed")
    await asyncio.to_thread(cli.restore, snapshot)
    assert (await pg_repo.require_debate(d.id, user_id="one")).title == "Before backup"
    assert (data / "kept.txt").read_text() == "retained user file"
    (snapshot / "data.tar").write_bytes(b"tampered")
    with pytest.raises((ValueError, SystemExit), match="manifest"):
        await asyncio.to_thread(cli.restore, snapshot)
