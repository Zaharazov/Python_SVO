import asyncio
from uuid import UUID

import pytest

from api_helpers import api_client, memory_runtime
from school_lab.api.correlation import CorrelationMiddleware
from school_lab.jobs.telemetry import correlation_id

def test_correlation_header_is_generated_for_error_responses_and_context_is_reset(context) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        async with api_client(runtime) as (client, _):
            response = await client.get("/jobs/missing", headers={"X-Correlation-ID": "PRIVATE_TOKEN"})
            assert response.status_code == 401
            identifier = response.headers["X-Correlation-ID"]
            assert str(UUID(identifier)) == identifier and identifier != "PRIVATE_TOKEN"
        assert correlation_id.get() is None

    asyncio.run(scenario())

def test_concurrent_requests_have_independent_correlation_contexts(raw, context) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        original = runtime.service.submit
        entered = asyncio.Event()
        observed = {}

        async def submit(*args, **kwargs):
            key = kwargs["idempotency_key"]
            observed[key] = correlation_id.get()
            if len(observed) == 2:
                entered.set()
            await entered.wait()
            assert correlation_id.get() == observed[key]
            return await original(*args, **kwargs)

        runtime.service.submit = submit
        async with api_client(runtime) as (client, _):
            await client.post("/submissions", json=raw, headers=headers["student"])

            async def request(key):
                return await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                         headers={**headers["student"], "Idempotency-Key": key})

            responses = await asyncio.wait_for(asyncio.gather(request("first"), request("second")), 2)
            assert all(response.status_code == 202 for response in responses)
            assert responses[0].headers["X-Correlation-ID"] == observed["first"]
            assert responses[1].headers["X-Correlation-ID"] == observed["second"]
            assert observed["first"] != observed["second"]
        assert correlation_id.get() is None

    asyncio.run(scenario())

def test_correlation_context_is_reset_after_unhandled_exception() -> None:
    async def scenario() -> None:
        async def broken(scope, receive, send):
            assert correlation_id.get() is not None
            raise RuntimeError("controlled failure")

        async def unused(*args):
            raise AssertionError("unexpected ASGI call")

        app = CorrelationMiddleware(broken)
        with pytest.raises(RuntimeError, match="controlled failure"):
            await app({"type": "http"}, unused, unused)
        assert correlation_id.get() is None

    asyncio.run(scenario())