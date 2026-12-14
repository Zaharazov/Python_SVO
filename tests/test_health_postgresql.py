import asyncio

from sqlalchemy import text

from api_helpers import api_client, auth_configuration
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.api.health import check_database
from school_lab.api.routes import ApiRuntime
from school_lab.storage.app import build_persistent_application
from school_lab.storage.database import open_database

def test_postgres_readiness_detects_missing_table_and_recovers() -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, schema):
            async with build_persistent_application(sessions) as app:
                auth, _ = auth_configuration()
                runtime = ApiRuntime(app.submissions, app.repository, app.service, auth, {},
                                     check_database=lambda: check_database(sessions),
                                     executor_ready=lambda: app.service.ready)
                async with api_client(runtime) as (client, _):
                    assert (await client.get("/health/ready")).status_code == 200
                    async with sessions.begin() as session:
                        await session.execute(text(f'ALTER TABLE "{schema}".analysis_attempts RENAME TO hidden_attempts'))
                    try:
                        assert (await client.get("/health/ready")).status_code == 503
                        assert (await client.get("/health/live")).status_code == 200
                    finally:
                        async with sessions.begin() as session:
                            await session.execute(text(f'ALTER TABLE "{schema}".hidden_attempts RENAME TO analysis_attempts'))
                    assert (await client.get("/health/ready")).status_code == 200
                assert app.service.ready
            assert not app.service.ready

    asyncio.run(scenario())

def test_real_connection_refusal_keeps_liveness_and_readiness_recovers() -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            async with open_database("postgresql+asyncpg://127.0.0.1:0/unavailable") as offline:
                available = False

                async def probe():
                    await check_database(sessions if available else offline.sessions)

                async with build_persistent_application(sessions) as app:
                    auth, _ = auth_configuration()
                    runtime = ApiRuntime(app.submissions, app.repository, app.service, auth, {},
                                         check_database=probe, executor_ready=lambda: app.service.ready)
                    async with api_client(runtime) as (client, _):
                        assert (await client.get("/health/ready")).status_code == 503
                        assert (await client.get("/health/live")).status_code == 200
                        available = True
                        assert (await client.get("/health/ready")).status_code == 200

    asyncio.run(scenario())