import asyncio
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect, text

from school_lab.storage.database import open_database
from school_lab.storage.models import Base

def test_postgresql_upgrade_downgrade_and_model_consistency() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Для проверки PostgreSQL нужен TEST_DATABASE_URL")
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    schema = "test_lab3_" + uuid4().hex

    def upgrade(connection: Connection) -> None:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")

    def verify(connection: Connection) -> None:
        assert set(inspect(connection).get_table_names(schema=schema)) == {
            "submissions", "analysis_jobs", "analysis_reports", "analysis_attempts", "teacher_decisions", "alembic_version",
        }
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []

    def downgrade(connection: Connection) -> None:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        assert inspect(connection).get_table_names(schema=schema) == ["alembic_version"]

    async def scenario() -> None:
        async with open_database(url) as database:
            async with database.engine.connect() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
                await connection.commit()
                try:
                    await connection.execute(text(f'SET search_path TO "{schema}"'))
                    await connection.commit()
                    await connection.run_sync(upgrade)
                    await connection.commit()
                    await connection.run_sync(verify)
                    await connection.commit()
                    await connection.run_sync(downgrade)
                    await connection.commit()
                    await connection.run_sync(upgrade)
                    await connection.commit()
                    await connection.run_sync(verify)
                finally:
                    await connection.rollback()
                    await connection.execute(text("SET search_path TO public"))
                    await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
                    await connection.commit()

    asyncio.run(scenario())