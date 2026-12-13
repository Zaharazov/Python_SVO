import asyncio

import pytest

from school_lab.jobs.retry import RetryPolicy, retry_operation

def test_retry_operation_returns_original_result_without_recreating_payload() -> None:
    async def scenario() -> None:
        result = object()
        payload = object()
        received = []
        delays = []

        async def operation():
            received.append(payload)
            if len(received) == 1:
                raise ConnectionError("temporarily unavailable")
            return result

        async def sleep(delay):
            delays.append(delay)

        actual = await retry_operation(operation, RetryPolicy(jitter=0), sleep=sleep)
        assert actual is result
        assert received == [payload, payload]
        assert delays == [0.1]

    asyncio.run(scenario())

def test_failure_of_backoff_does_not_repeat_the_operation() -> None:
    async def scenario() -> None:
        calls = 0
        expected = ConnectionError("waiting failed")

        async def operation():
            nonlocal calls
            calls += 1
            raise ConnectionError("operation failed")

        async def sleep(delay):
            raise expected

        with pytest.raises(ConnectionError) as caught:
            await retry_operation(operation, RetryPolicy(), sleep=sleep)
        assert caught.value is expected and calls == 1

    asyncio.run(scenario())

def test_retry_operation_propagates_cancellation_without_another_call() -> None:
    async def scenario() -> None:
        waiting, never = asyncio.Event(), asyncio.Event()
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise ConnectionError("offline")

        async def sleep(delay):
            waiting.set()
            await never.wait()

        task = asyncio.create_task(retry_operation(operation, RetryPolicy(), sleep=sleep))
        await asyncio.wait_for(waiting.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == 1

    asyncio.run(scenario())