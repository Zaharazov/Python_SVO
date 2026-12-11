import asyncio

from alembic import context
from sqlalchemy import Connection

from school_lab.storage.database import open_database
from school_lab.storage.models import Base

def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()

async def run_online() -> None:
    async with open_database() as database:
        async with database.engine.connect() as connection:
            await connection.run_sync(run_migrations)

if context.is_offline_mode():
    context.configure(dialect_name="postgresql", target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    provided = context.config.attributes.get("connection")
    if provided is not None:
        if not isinstance(provided, Connection):
            raise TypeError("Ожидается SQLAlchemy Connection")
        run_migrations(provided)
    else:
        asyncio.run(run_online())