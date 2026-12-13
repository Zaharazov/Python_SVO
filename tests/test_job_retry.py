import asyncio
import random

import pytest

from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.jobs.failures import TransientAnalysisFailure
from school_lab.jobs.retry import RetryPolicy, retry_operation

def test_exponential_backoff_is_capped() -> None:
    policy = RetryPolicy(max_attempts=6, initial_delay=0.25, max_delay=1, jitter=0)
    assert [policy.delay_after(attempt) for attempt in range(1, 6)] == [0.25, 0.5, 1, 1, 1]

def test_jitter_uses_injected_generator_and_respects_cap() -> None:
    policy = RetryPolicy(max_attempts=4, initial_delay=1, max_delay=3, jitter=2)
    assert policy.delay_after(1, random_value=lambda: 0) == 1
    assert policy.delay_after(1, random_value=lambda: 0.25) == 1.5
    assert policy.delay_after(2, random_value=lambda: 1) == 3

def test_jitter_is_reproducible_with_a_fixed_generator() -> None:
    policy = RetryPolicy(max_attempts=5, initial_delay=0.1, max_delay=5, jitter=0.2)
    first, second = random.Random(42), random.Random(42)
    assert [policy.delay_after(i, random_value=first.random) for i in range(1, 5)] == [
        policy.delay_after(i, random_value=second.random) for i in range(1, 5)
    ]

def test_disabled_jitter_does_not_call_generator() -> None:
    def unexpected() -> float:
        raise AssertionError("randomness is disabled")

    assert RetryPolicy(jitter=0).delay_after(1, random_value=unexpected) == 0.1

def test_large_attempt_number_does_not_overflow() -> None:
    policy = RetryPolicy(max_attempts=100_001, initial_delay=0.1, max_delay=10, jitter=0)
    assert policy.delay_after(100_000) == 10

def test_zero_delay_is_allowed_without_waiting() -> None:
    policy = RetryPolicy(initial_delay=0, max_delay=0, jitter=0)
    assert policy.delay_after(1) == 0

@pytest.mark.parametrize("options", [
    {"max_attempts": 0}, {"max_attempts": -1}, {"max_attempts": True}, {"max_attempts": 1.5},
    {"initial_delay": -1}, {"initial_delay": float("nan")}, {"initial_delay": True},
    {"max_delay": -1}, {"max_delay": float("inf")},
    {"jitter": -0.1}, {"jitter": float("nan")}, {"jitter": True},
    {"initial_delay": 2, "max_delay": 1},
])
def test_invalid_retry_configuration_is_rejected(options: dict) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**options)

@pytest.mark.parametrize("attempt", [0, -1, 3, 4, True, 1.5])
def test_delay_requires_an_available_next_attempt(attempt) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=3).delay_after(attempt)

@pytest.mark.parametrize("sample", [-0.1, 1.1, float("nan"), float("inf"), True, "0.5"])
def test_invalid_random_samples_are_rejected(sample) -> None:
    with pytest.raises(ValueError):
        RetryPolicy().delay_after(1, random_value=lambda: sample)

def test_retry_operation_returns_original_result_without_recreating_payload() -> None:
    async def scenario() -> None:
        result = object()
        payload = object()
        received = []
        delays = []

        async def operation():
            received.append(payload)
            if len(received) < 3:
                raise ConnectionError("temporarily unavailable")
            return result

        async def sleep(delay):
            delays.append(delay)

        actual = await retry_operation(
            operation, RetryPolicy(initial_delay=1, max_delay=5, jitter=0.5),
            sleep=sleep, random_value=lambda: 0.5,
        )
        assert actual is result
        assert received == [payload, payload, payload]
        assert delays == [1.25, 2.25]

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

def test_retry_notification_counts_only_attempts_that_start() -> None:
    async def scenario() -> None:
        calls, notifications = [], []

        async def operation():
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("PRIVATE_TOKEN")
            return "done"

        result = await retry_operation(
            operation, RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
            on_retry=lambda attempt, code: notifications.append((attempt, code)),
        )
        assert result == "done"
        assert notifications == [(2, "dependency_unavailable"), (3, "dependency_unavailable")]

    asyncio.run(scenario())

def test_cancelled_backoff_does_not_increment_actual_retry_count() -> None:
    async def scenario() -> None:
        entered, never = asyncio.Event(), asyncio.Event()
        notifications = []

        async def operation():
            raise ConnectionError("offline")

        async def sleep(delay):
            entered.set()
            await never.wait()

        task = asyncio.create_task(retry_operation(
            operation, RetryPolicy(), sleep=sleep,
            on_retry=lambda attempt, code: notifications.append((attempt, code)),
        ))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert notifications == []

    asyncio.run(scenario())

@pytest.mark.parametrize("attempts", [1, 3])
def test_retry_exhaustion_preserves_last_error_and_attempt_limit(attempts) -> None:
    async def scenario() -> None:
        calls, delays = [], []
        errors = [TransientAnalysisFailure(str(i)) for i in range(attempts)]

        async def operation():
            calls.append(1)
            raise errors[len(calls) - 1]

        async def sleep(delay):
            delays.append(delay)

        with pytest.raises(TransientAnalysisFailure) as caught:
            await retry_operation(operation, RetryPolicy(max_attempts=attempts, jitter=0), sleep=sleep)
        assert caught.value is errors[-1]
        assert len(calls) == attempts and len(delays) == attempts - 1

    asyncio.run(scenario())

@pytest.mark.parametrize("error", [
    AnalysisFailure("invalid report"), SyntaxError("invalid source"), ValueError("invalid payload"),
    SubmissionError(ErrorCode.SCHEMA_ERROR, "code", "invalid schema"),
    TimeoutError("unknown outcome"), RuntimeError("unexpected error"),
])
def test_permanent_error_is_propagated_without_delay_or_retry(error) -> None:
    async def scenario() -> None:
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise error

        async def unexpected_sleep(delay):
            raise AssertionError("permanent errors must not wait")

        with pytest.raises(type(error)) as caught:
            await retry_operation(operation, RetryPolicy(), sleep=unexpected_sleep)
        assert caught.value is error and calls == 1

    asyncio.run(scenario())

def test_cancellation_during_operation_is_not_retried() -> None:
    async def scenario() -> None:
        entered, never = asyncio.Event(), asyncio.Event()
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            entered.set()
            await never.wait()

        task = asyncio.create_task(retry_operation(operation, RetryPolicy()))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == 1

    asyncio.run(scenario())

def test_successful_operation_does_not_sleep_or_retry() -> None:
    async def scenario() -> None:
        result = object()
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            return result

        async def unexpected_sleep(delay):
            raise AssertionError("successful operation must not wait")

        assert await retry_operation(operation, RetryPolicy(), sleep=unexpected_sleep) is result
        assert calls == 1

    asyncio.run(scenario())