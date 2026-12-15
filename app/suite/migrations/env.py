"""Run schema migrations through the suite's file-backed migrate credentials."""

import asyncio

from alembic import context
from suite_common.db import Base, create_engine

from app.suite import models  # noqa: F401
from app.suite.settings import Settings


def run(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def main():
    engine = create_engine(Settings(), hide_parameters=True)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(run)
    finally:
        await engine.dispose()


asyncio.run(main())
