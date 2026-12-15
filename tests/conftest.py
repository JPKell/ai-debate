"""Fixtures for migration tests; production data is never used."""

import os

import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from suite_common.db import Base, session_factory

from app.suite.repository import DebatesRepository


@pytest_asyncio.fixture
async def pg_repo():
    """A clean schema in the explicit throwaway Postgres, with no skipped contracts."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        raise RuntimeError("Run make test with throwaway Postgres")
    engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield DebatesRepository(session_factory(engine))
    finally:
        await engine.dispose()
