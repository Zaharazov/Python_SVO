import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from school_lab.storage.database import open_database

def get_postgres_url() -> str:
    value = os.environ.get("TEST_DATABASE_URL")
    if not value:
        pytest.skip("Для проверки PostgreSQL нужен TEST_DATABASE_URL")
    return value

@asynccontextmanager
async def isolated_storage(url):
    schema = "test_repositories_" + uuid4().hex
    async with open_database(url) as database:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            engine = database.engine.execution_options(schema_translate_map={None: schema})
            async with engine.begin() as connection:
                await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                config = Config(str(Path(__file__).parent.parent / "alembic.ini"))

                def upgrade(sync_connection):
                    config.attributes["connection"] = sync_connection
                    command.upgrade(config, "head")

                await connection.run_sync(upgrade)
            yield async_sessionmaker(engine, expire_on_commit=False), schema
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))