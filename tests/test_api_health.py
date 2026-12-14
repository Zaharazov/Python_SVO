import asyncio
import io
import logging
import traceback
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from asyncpg import InvalidPasswordError
from sqlalchemy.exc import IntegrityError, OperationalError

from api_helpers import api_client, memory_runtime
from school_lab.api.app import create_app

def test_dependency_outage_changes_readiness_but_not_liveness_and_can_recover(context) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        available = False

        async def check():
            if not available:
                raise ConnectionRefusedError("PRIVATE_PASSWORD")

        runtime = replace(runtime, check_database=check)
        async with api_client(runtime) as (client, _):
            live = await client.get("/health/live")
            assert live.status_code == 200 and live.json() == {"status": "alive"}
            response = await client.get("/health/ready")
            assert response.status_code == 503 and response.json() == {"status": "not_ready"}
            assert "PRIVATE" not in response.text
            available = True
            assert (await client.get("/health/ready")).status_code == 200

    asyncio.run(scenario())

def test_unready_executor_rejects_work_without_accessing_storage(context, raw) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        runtime = replace(runtime, executor_ready=lambda: False)
        async with api_client(runtime) as (client, _):
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/health/ready")).status_code == 503
            response = await client.post("/submissions", json=raw, headers=headers["student"])
            assert response.status_code == 503
            assert await runtime.submissions.get(raw["submission_id"]) is None
            assert (await client.get("/jobs/missing", headers=headers["student"])).status_code == 404

    asyncio.run(scenario())

@pytest.mark.parametrize("error,status", [
    (ConnectionRefusedError("PRIVATE_PASSWORD"), 503),
    (InvalidPasswordError("PRIVATE_PASSWORD"), 503),
    (OperationalError("PRIVATE_SQL", {"token": "PRIVATE_TOKEN"}, Exception("PRIVATE_PASSWORD"), connection_invalidated=True), 503),
    (IntegrityError("PRIVATE_SQL", {"token": "PRIVATE_TOKEN"}, Exception("PRIVATE_PASSWORD")), 500),
])
def test_storage_errors_have_safe_http_responses(context, raw, monkeypatch, error, status) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)

        async def unavailable(*args):
            raise error

        monkeypatch.setattr(runtime.submissions, "get", unavailable)
        async with api_client(runtime) as (client, _):
            response = await client.get("/submissions/sub-100/reports", headers=headers["student"])
            assert response.status_code == status and "PRIVATE" not in response.text
            assert "X-Correlation-ID" in response.headers

    asyncio.run(scenario())

def test_readiness_probe_is_cancelled_at_deadline(context, monkeypatch) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        cancelled = asyncio.Event()

        async def blocked():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        timeout = asyncio.timeout
        monkeypatch.setattr("school_lab.api.health.asyncio.timeout", lambda duration: timeout(0.01))
        async with api_client(replace(runtime, check_database=blocked)) as (client, _):
            assert (await client.get("/health/ready")).status_code == 503
            assert cancelled.is_set()
            assert (await client.get("/health/live")).status_code == 200

    asyncio.run(scenario())

@pytest.mark.parametrize("phase", ["startup", "shutdown"])
def test_lifespan_traceback_logged_like_uvicorn_does_not_expose_storage_secrets(context, phase) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        error = OperationalError("PRIVATE_SQL", {"password": "PRIVATE_PASSWORD"},
                                 ConnectionError("PRIVATE_CONNECTION_STRING"))

        @asynccontextmanager
        async def factory():
            if phase == "startup":
                raise error
            yield runtime
            raise error

        app = create_app(runtime_factory=factory)
        stream = io.StringIO()
        logger = logging.Logger("isolated lifespan")
        logger.addHandler(logging.StreamHandler(stream))
        try:
            async with app.router.lifespan_context(app):
                pass
        except RuntimeError:
            logger.error(traceback.format_exc())
        else:
            raise AssertionError("storage failure was hidden")
        assert "PRIVATE_" not in stream.getvalue()
        assert "RuntimeError" in stream.getvalue()
        assert not hasattr(app.state, "runtime")

    asyncio.run(scenario())