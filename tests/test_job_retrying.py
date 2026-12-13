import asyncio

import pytest

from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.jobs.failures import TransientAnalysisFailure
from school_lab.jobs.retry import RetryPolicy
from school_lab.jobs.retrying import RetryingJobAdapter
from school_lab.parser import parse_submission

class ScriptedAdapter:
    def __init__(self, report, outcomes=()) -> None:
        self.report = report
        self.outcomes = list(outcomes)
        self.calls = []
        self.closed = False

    async def run(self, submission_id, analyzer_name, context):
        self.calls.append((submission_id, analyzer_name, context))
        if self.outcomes:
            raise self.outcomes.pop(0)
        return self.report

    async def aclose(self):
        self.closed = True

def test_transient_failures_retry_and_preserve_request_and_report(raw, context) -> None:
    async def scenario() -> None:
        report = LengthAnalyzer().analyze(parse_submission(raw), context)
        source = ScriptedAdapter(report, [TransientAnalysisFailure("offline"), ConnectionError("offline")])
        delays = []

        async def sleep(delay):
            delays.append(delay)

        adapter = RetryingJobAdapter(source, RetryPolicy(initial_delay=1, max_delay=5, jitter=0.5),
                                     sleep=sleep, random_value=lambda: 0.5)
        assert await adapter.run("sub-100", "length", context) is report
        assert source.calls == [("sub-100", "length", context)] * 3
        assert delays == [1.25, 2.25]

    asyncio.run(scenario())

@pytest.mark.parametrize("attempts", [1, 3])
def test_exhaustion_raises_last_error_with_exact_attempt_limit(context, attempts) -> None:
    async def scenario() -> None:
        errors = [TransientAnalysisFailure(str(i)) for i in range(attempts)]
        last_error = errors[-1]
        source = ScriptedAdapter(None, errors)
        delays = []

        async def sleep(delay):
            delays.append(delay)

        adapter = RetryingJobAdapter(source, RetryPolicy(max_attempts=attempts, jitter=0), sleep=sleep)
        with pytest.raises(TransientAnalysisFailure) as caught:
            await adapter.run("sub-100", "length", context)
        assert caught.value is last_error
        assert len(source.calls) == attempts
        assert len(delays) == attempts - 1

    asyncio.run(scenario())

@pytest.mark.parametrize("error", [
    AnalysisFailure("invalid report"), SyntaxError("invalid source"), ValueError("invalid payload"),
    SubmissionError(ErrorCode.SCHEMA_ERROR, "code", "invalid schema"),
    TimeoutError("unknown outcome"), RuntimeError("unexpected error"),
])
def test_permanent_error_is_propagated_without_delay_or_retry(context, error) -> None:
    async def scenario() -> None:
        source = ScriptedAdapter(None, [error])

        async def unexpected_sleep(delay):
            raise AssertionError("permanent errors must not wait")

        adapter = RetryingJobAdapter(source, RetryPolicy(), sleep=unexpected_sleep)
        with pytest.raises(type(error)) as caught:
            await adapter.run("sub-100", "length", context)
        assert caught.value is error
        assert len(source.calls) == 1

    asyncio.run(scenario())

def test_cancellation_during_backoff_prevents_next_attempt(context) -> None:
    async def scenario() -> None:
        source = ScriptedAdapter(None, [TransientAnalysisFailure("offline")])
        waiting = asyncio.Event()
        never = asyncio.Event()

        async def sleep(delay):
            waiting.set()
            await never.wait()

        adapter = RetryingJobAdapter(source, RetryPolicy(), sleep=sleep)
        task = asyncio.create_task(adapter.run("sub-100", "length", context))
        await asyncio.wait_for(waiting.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(source.calls) == 1

    asyncio.run(scenario())

def test_cancellation_during_analysis_is_not_retried(context) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        never = asyncio.Event()

        class Adapter:
            calls = 0

            async def run(self, submission_id, analyzer_name, context):
                self.calls += 1
                entered.set()
                await never.wait()

        source = Adapter()
        adapter = RetryingJobAdapter(source, RetryPolicy())
        task = asyncio.create_task(adapter.run("sub-100", "length", context))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert source.calls == 1

    asyncio.run(scenario())

def test_adapter_without_failures_does_not_sleep(raw, context) -> None:
    async def scenario() -> None:
        report = LengthAnalyzer().analyze(parse_submission(raw), context)
        source = ScriptedAdapter(report)

        async def unexpected_sleep(delay):
            raise AssertionError("successful analysis must not wait")

        adapter = RetryingJobAdapter(source, RetryPolicy(), sleep=unexpected_sleep)
        assert await adapter.run("sub-100", "length", context) is report
        assert len(source.calls) == 1
        await adapter.aclose()
        assert source.closed

    asyncio.run(scenario())

def test_nonclosable_adapter_is_supported(context) -> None:
    class Adapter:
        async def run(self, submission_id, analyzer_name, context):
            raise AnalysisFailure("unused")

    async def scenario() -> None:
        await RetryingJobAdapter(Adapter(), RetryPolicy()).aclose()

    asyncio.run(scenario())