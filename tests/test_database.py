import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from school_lab.storage.database import open_database

URL = "postgresql+asyncpg://localhost/school_lab"

def test_database_uses_asyncpg_and_creates_independent_sessions_without_connecting() -> None:
    async def scenario() -> None:
        async with open_database(URL) as database:
            assert database.engine.dialect.name == "postgresql"
            assert database.engine.dialect.driver == "asyncpg"
            assert database.engine.sync_engine.hide_parameters
            assert database.sessions.kw["expire_on_commit"] is False
            ready = asyncio.Event()
            sessions = []

            async def consumer() -> None:
                async with database.sessions() as session:
                    sessions.append(session)
                    if len(sessions) == 2:
                        ready.set()
                    await asyncio.wait_for(ready.wait(), 2)

            await asyncio.gather(consumer(), consumer())
            assert all(isinstance(s, AsyncSession) for s in sessions)
            assert sessions[0] is not sessions[1]

    asyncio.run(scenario())

def test_database_url_comes_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", URL)

    async def scenario() -> None:
        async with open_database() as database:
            assert database.engine.url.database == "school_lab"

    asyncio.run(scenario())

def test_database_requires_explicit_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    async def scenario() -> None:
        with pytest.raises(ValueError, match="DATABASE_URL"):
            async with open_database():
                pass

    asyncio.run(scenario())

def test_database_disposes_engine_after_body_error(monkeypatch: pytest.MonkeyPatch) -> None:
    dispose = AsyncMock()
    monkeypatch.setattr(AsyncEngine, "dispose", dispose)

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match="body error"):
            async with open_database(URL):
                raise RuntimeError("body error")
        dispose.assert_awaited_once()

    asyncio.run(scenario())

@pytest.mark.parametrize("url", ["sqlite+aiosqlite://", "postgresql://localhost/school_lab"])
def test_database_rejects_other_backends_and_sync_drivers(url: str) -> None:
    async def scenario() -> None:
        with pytest.raises(ValueError, match="asyncpg"):
            async with open_database(url):
                pass

    asyncio.run(scenario())