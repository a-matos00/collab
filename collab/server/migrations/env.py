"""Alembic environment of the collab server. The server runs the migrations itself (db.migrate) on the connection it
passes in; to make a new revision from the tables in db.py, run from collab/server:

    alembic -c migrations/alembic.ini revision --autogenerate -m "what changed"

with COLLAB_DATABASE_URL naming a database that is at the newest revision.
"""

import asyncio
import os

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from collab.server.db import metadata


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_with_own_engine(url: str) -> None:
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(run)
    await engine.dispose()


connection = context.config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    asyncio.run(run_with_own_engine(os.environ["COLLAB_DATABASE_URL"]))
