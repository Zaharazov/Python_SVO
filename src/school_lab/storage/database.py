import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

@dataclass(frozen=True, slots=True)
class Database:
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

@asynccontextmanager
async def open_database(url: str | None = None) -> AsyncIterator[Database]:
    value = os.environ.get("DATABASE_URL") if url is None else url
    if not value:
        raise ValueError("Не задан DATABASE_URL")
    parsed = make_url(value)
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("Требуется PostgreSQL с драйвером asyncpg")
    engine = create_async_engine(parsed, pool_pre_ping=True, hide_parameters=True,
                                 connect_args={"timeout": 2}, pool_timeout=2)
    try:
        yield Database(engine, async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()