import asyncio
import io
import json
import logging
import traceback
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from job_helpers import ControlledJobAdapter
from school_lab.analyzers import LengthAnalyzer
from school_lab.hashing import stable_hash
from school_lab.jobs.executor import QueueFullError
from school_lab.jobs.models import AnalysisAttempt, AnalysisJob, JobStatus
from school_lab.jobs.failures import TransientAnalysisFailure
from school_lab.jobs.retry import RetryPolicy
from school_lab.errors import AnalysisFailure
from school_lab.jobs.persistent import PersistentJobService
from school_lab.jobs.repository import InMemoryJobRepository
from school_lab.jobs.requests import JobRequestResult
from school_lab.jobs.telemetry import JobJournal, correlation_id
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry

@pytest.mark.parametrize("secondary", [False, True])
def test_full_traceback_does_not_expose_storage_exception_secrets(raw, context, monkeypatch, secondary) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)

        async def broken_start(identifier):
            raise RuntimeError("PRIVATE_SOURCE PRIVATE_TOKEN PRIVATE_PASSWORD")

        async def broken_record(identifier, error):
            raise ConnectionError("PRIVATE_CONNECTION_STRING")

        monkeypatch.setattr(repository, "start", broken_start)
        if secondary:
            monkeypatch.setattr(repository, "record_execution_error", broken_record)
        await service.__aenter__()
        request = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup) as failure:
            await asyncio.wait_for(service.wait(request.job.job_id), 2)
        rendered = "".join(traceback.format_exception(failure.value))
        assert "PRIVATE_" not in rendered
        assert request.job.job_id in rendered
        with pytest.raises(ExceptionGroup) as closing:
            await service.aclose()
        assert "PRIVATE_" not in "".join(traceback.format_exception(closing.value))

    asyncio.run(scenario())

def test_adapter_shutdown_traceback_does_not_expose_private_message(raw, context, monkeypatch) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context)

        async def broken_close():
            raise ConnectionError("PRIVATE_PASSWORD PRIVATE_CONNECTION_STRING")

        monkeypatch.setattr(adapter, "aclose", broken_close, raising=False)
        await service.__aenter__()
        with pytest.raises(ExceptionGroup) as failure:
            await service.aclose()
        rendered = "".join(traceback.format_exception(failure.value))
        assert "PRIVATE_" not in rendered
        assert "dependency_unavailable" in rendered and "shutdown" in rendered

    asyncio.run(scenario())

class MemoryStorage:
    def __init__(self, report):
        self.store = InMemoryJobRepository()
        self.report = report
        self.keys = {}
        self.contexts = {}
        self.errors = {}
        self.recovered = False
        self.request_entered = asyncio.Event()
        self.request_release = asyncio.Event()
        self.request_release.set()
        self.fail_writes = False
        self.attempt_records = {}

    def close_attempts(self, job, error=None):
        for key, attempt in list(self.attempt_records.items()):
            if attempt.job_id == job.job_id and attempt.status == JobStatus.RUNNING:
                self.attempt_records[key] = replace(
                    attempt, status=job.status, finished_at=job.finished_at,
                    error_code=None if error is None else error.code,
                    error_message=None if error is None else error.message,
                )

    async def begin_attempt(self, identifier, attempt_no):
        if self.store.get(identifier).status != JobStatus.RUNNING:
            return False
        self.attempt_records[identifier, attempt_no] = AnalysisAttempt(
            identifier, attempt_no, JobStatus.RUNNING, datetime.now(UTC),
        )
        return True

    async def fail_attempt(self, identifier, attempt_no, error):
        key = (identifier, attempt_no)
        attempt = self.attempt_records[key]
        if attempt.status == JobStatus.RUNNING:
            self.attempt_records[key] = replace(
                attempt, status=JobStatus.FAILED, finished_at=datetime.now(UTC),
                error_code=error.code, error_message=error.message,
            )

    async def attempts(self, identifier):
        return [v for k, v in sorted(self.attempt_records.items()) if k[0] == identifier]

    async def request(self, submission_id, analyzer_id, context, *, requested_by, idempotency_key, allow_create=True):
        self.request_entered.set()
        await self.request_release.wait()
        key = (requested_by, idempotency_key)
        if key in self.keys:
            return JobRequestResult(self.store.get(self.keys[key]), False)
        if not allow_create:
            raise QueueFullError("full")
        job = AnalysisJob(f"job-{len(self.keys)}", submission_id, self.report.submission_hash,
                          analyzer_id, stable_hash(context.config_payload()), attempt_no=len(self.keys) + 1)
        self.store.add(job)
        self.contexts[job.job_id] = context
        self.keys[key] = job.job_id
        return JobRequestResult(job, True)

    async def get(self, identifier):
        return self.store.get(identifier)

    async def start(self, identifier):
        job = self.store.get(identifier)
        return self.store.transition(identifier, JobStatus.RUNNING) if job.status == JobStatus.PENDING else job

    async def stop(self, identifier, status, error=None):
        job = self.store.get(identifier)
        if job is None:
            raise KeyError(identifier)
        if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
            job = self.store.transition(identifier, status)
            if error is not None:
                self.errors[identifier] = error
            self.close_attempts(job, error)
        return job

    async def complete_if_running(self, identifier, report):
        if self.fail_writes:
            raise RuntimeError("storage failure")
        job = self.store.get(identifier)
        if job.status == JobStatus.RUNNING:
            job = self.store.complete(identifier, report)
            self.close_attempts(job)
        return job

    async def record_execution_error(self, identifier, error):
        job = self.store.get(identifier)
        status = JobStatus.CANCELLED if job.status == JobStatus.PENDING else JobStatus.FAILED
        return await self.stop(identifier, status, error)

    async def get_context(self, identifier):
        return self.contexts[identifier]

    async def recover_interrupted(self):
        self.recovered = True
        return []

    async def get_report(self, identifier):
        return self.store.get_report(identifier)

    async def get_error(self, identifier):
        return self.errors.get(identifier)

def components(raw, context, *, concurrency=1, queue=1, timeout=5, **retry_options):
    report = LengthAnalyzer().analyze(parse_submission(raw), context)
    repository = MemoryStorage(report)
    adapter = ControlledJobAdapter(report)
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    service = PersistentJobService(repository, adapter, registry, concurrency_limit=concurrency,
                                   queue_limit=queue, job_timeout=timeout, **retry_options)
    return repository, adapter, service

async def submit(service, context, key):
    return await service.submit("sub-100", "length", context, requested_by="student", idempotency_key=key)

def test_persistent_scheduling_limit_and_repeat_while_full(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context, concurrency=3, queue=17)
        async with service:
            assert repository.recovered
            jobs = [await submit(service, context, str(i)) for i in range(20)]
            await asyncio.wait_for(adapter.wait_started(3), 2)
            assert adapter.peak_active == adapter.active == 3
            duplicate = await submit(service, context, "0")
            assert not duplicate.created and duplicate.job.job_id == jobs[0].job.job_id
            with pytest.raises(QueueFullError):
                await submit(service, context, "overflow")
            adapter.release.set()
            await asyncio.wait_for(service.join(), 2)
            assert adapter.finished == 20 and adapter.active == 0
            for result in jobs:
                assert (await service.get(result.job.job_id)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_persistent_cancel_and_timeout_keep_slot_during_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context, queue=0, timeout=0.01)
        adapter.mode = "hang"
        adapter.cleanup_release = asyncio.Event()
        async with service:
            result = await submit(service, context, "first")
            await asyncio.wait_for(adapter.cancel_started.wait(), 2)
            terminal = await service.get(result.job.job_id)
            assert terminal.status == JobStatus.TIMED_OUT
            assert (await service.get_error(result.job.job_id)).code == "timeout"
            assert (await service.cancel(result.job.job_id)) == terminal
            try:
                with pytest.raises(QueueFullError):
                    await submit(service, context, "second")
                assert adapter.active == 1
                assert await service.get_report(result.job.job_id) is None
            finally:
                adapter.cleanup_release.set()
            assert await asyncio.wait_for(service.wait(result.job.job_id), 2) == terminal

    asyncio.run(scenario())

def test_cancel_waiting_job_frees_queue_and_does_not_start_it(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context)
        async with service:
            first = await submit(service, context, "first")
            await asyncio.wait_for(adapter.wait_started(1), 2)
            pending = await submit(service, context, "pending")
            cancelled = await service.cancel(pending.job.job_id)
            assert cancelled.status == JobStatus.CANCELLED and cancelled.started_at is None
            third = await submit(service, context, "third")
            adapter.release.set()
            await asyncio.wait_for(service.join(), 2)
            assert adapter.finished == 2
            assert (await service.get(first.job.job_id)).status == JobStatus.SUCCEEDED
            assert (await service.get(third.job.job_id)).status == JobStatus.SUCCEEDED
            with pytest.raises(KeyError):
                await service.get("missing")

    asyncio.run(scenario())

def test_cancelled_submit_finishes_admission_before_propagating_cancellation(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        repository.request_release.clear()
        async with service:
            task = asyncio.create_task(submit(service, context, "key"))
            await asyncio.wait_for(repository.request_entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            repository.request_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(adapter.wait_started(1), 2)
            repeated = await submit(service, context, "key")
            assert not repeated.created
            adapter.release.set()
            assert (await asyncio.wait_for(service.wait(repeated.job.job_id), 2)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_close_waits_for_inflight_admission_and_adapter_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        repository.request_release.clear()
        await service.__aenter__()
        task = asyncio.create_task(submit(service, context, "key"))
        await asyncio.wait_for(repository.request_entered.wait(), 2)
        close = asyncio.create_task(service.aclose())
        await asyncio.sleep(0)
        repository.request_release.set()
        result = await task
        await asyncio.wait_for(close, 2)
        assert (await service.get(result.job.job_id)).status == JobStatus.CANCELLED
        assert adapter.active == 0
        with pytest.raises(RuntimeError):
            await submit(service, context, "new")

    asyncio.run(scenario())

def test_storage_failure_is_observable_and_does_not_leave_running_adapter(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        await service.__aenter__()
        repository.fail_writes = True
        adapter.release.set()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup):
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        with pytest.raises(ExceptionGroup):
            await service.aclose()
        assert adapter.active == 0
        assert (await service.get(result.job.job_id)).status == JobStatus.FAILED
        assert (await service.get_error(result.job.job_id)).code == "execution_error"

    asyncio.run(scenario())

def test_cancelled_close_still_waits_for_actual_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context)
        adapter.cleanup_release = asyncio.Event()
        await service.__aenter__()
        result = await submit(service, context, "key")
        await asyncio.wait_for(adapter.wait_started(1), 2)
        close = asyncio.create_task(service.aclose())
        try:
            await asyncio.wait_for(adapter.cancel_started.wait(), 2)
            close.cancel()
            await asyncio.sleep(0)
            assert not close.done() and adapter.active == 1
            assert (await service.get(result.job.job_id)).status == JobStatus.CANCELLED
        finally:
            adapter.cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await close
        assert adapter.active == 0
        await service.join()

    asyncio.run(scenario())

@pytest.mark.parametrize("after_start", [False, True])
def test_start_failure_uses_saved_status_and_exposes_safe_error_code(raw: dict, context, monkeypatch, after_start: bool) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        original_start = repository.start

        async def broken_start(identifier):
            if after_start:
                await original_start(identifier)
            raise RuntimeError("start failure")

        monkeypatch.setattr(repository, "start", broken_start)
        await service.__aenter__()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup) as failure:
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        assert len(failure.value.exceptions) == 1
        assert isinstance(failure.value.exceptions[0], RuntimeError)
        assert failure.value.exceptions[0].code == "unexpected_error"
        job = await service.get(result.job.job_id)
        assert job.status == (JobStatus.FAILED if after_start else JobStatus.CANCELLED)
        assert (job.started_at is not None) == after_start
        assert job.finished_at is not None
        assert (await service.get_error(job.job_id)).code == "execution_error"
        assert await service.get_report(job.job_id) is None
        assert adapter.started == []
        with pytest.raises(ExceptionGroup):
            await service.aclose()

    asyncio.run(scenario())

def test_start_and_error_recording_failures_are_both_observable(raw: dict, context, monkeypatch) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)

        async def broken_start(identifier):
            raise RuntimeError("start failure")

        async def broken_record(identifier, error):
            raise ConnectionError("storage unavailable")

        monkeypatch.setattr(repository, "start", broken_start)
        monkeypatch.setattr(repository, "record_execution_error", broken_record)
        await service.__aenter__()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup) as failure:
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        assert failure.value.subgroup(RuntimeError) is not None
        assert {error.code for error in failure.value.exceptions} == {"unexpected_error", "dependency_unavailable"}
        assert (await service.get(result.job.job_id)).status == JobStatus.PENDING
        assert adapter.active == 0 and adapter.started == []
        with pytest.raises(ExceptionGroup):
            await service.aclose()

    asyncio.run(scenario())

def test_transient_retries_preserve_attempt_history_and_one_report(raw, context) -> None:
    async def scenario() -> None:
        delays = []

        async def sleep(delay):
            delays.append(delay)

        repository, adapter, service = components(
            raw, context, retry_policy=RetryPolicy(initial_delay=1, max_delay=5, jitter=0.5),
            retry_sleep=sleep, retry_random=lambda: 0.5,
        )
        calls = 0

        async def flaky(identifier, analyzer, config):
            nonlocal calls
            calls += 1
            if calls < 3:
                raise TransientAnalysisFailure("offline")
            return repository.report

        adapter.run = flaky
        async with service:
            result = await submit(service, context, "key")
            job = await asyncio.wait_for(service.wait(result.job.job_id), 2)
            assert job.status == JobStatus.SUCCEEDED and job.attempt_no == 1
            assert delays == [1.25, 2.25] and calls == 3
            history = await repository.attempts(job.job_id)
            assert [a.attempt_no for a in history] == [1, 2, 3]
            assert [a.status for a in history] == [JobStatus.FAILED, JobStatus.FAILED, JobStatus.SUCCEEDED]
            assert [a.error_code for a in history] == ["dependency_unavailable", "dependency_unavailable", None]
            assert all(a.finished_at >= a.started_at for a in history)
            assert await service.get_report(job.job_id) == repository.report
            assert await service.get_error(job.job_id) is None
            repeated = await submit(service, context, "key")
            assert not repeated.created and repeated.job.job_id == job.job_id
            assert await repository.attempts(job.job_id) == history

    asyncio.run(scenario())

@pytest.mark.parametrize("error", [AnalysisFailure("bad report"), SyntaxError("bad source"), ValueError("bad input")])
def test_permanent_failure_stops_persistent_retry_loop(raw, context, error) -> None:
    async def scenario() -> None:
        async def unexpected_sleep(delay):
            raise AssertionError("permanent failure must not wait")

        repository, adapter, service = components(raw, context, retry_sleep=unexpected_sleep)

        async def fail(identifier, analyzer, config):
            raise error

        adapter.run = fail
        async with service:
            result = await submit(service, context, "key")
            job = await asyncio.wait_for(service.wait(result.job.job_id), 2)
            assert job.status == JobStatus.FAILED
            history = await repository.attempts(job.job_id)
            assert len(history) == 1 and history[0].status == JobStatus.FAILED
            assert await service.get_report(job.job_id) is None

    asyncio.run(scenario())

def test_persistent_retries_stop_at_max_attempts(raw, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(
            raw, context, retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        )

        async def fail(identifier, analyzer, config):
            raise TransientAnalysisFailure("offline")

        adapter.run = fail
        async with service:
            result = await submit(service, context, "key")
            job = await asyncio.wait_for(service.wait(result.job.job_id), 2)
            history = await repository.attempts(job.job_id)
            assert job.status == JobStatus.FAILED
            assert len(history) == 3 and all(a.status == JobStatus.FAILED for a in history)
            assert (await service.get_error(job.job_id)).code == "dependency_unavailable"
            summary = service.summary()
            assert summary.analysis_retries == 2 and summary.save_retries == 0
            assert summary.jobs_by_status["failed"] == 1

    asyncio.run(scenario())

@pytest.mark.parametrize("termination", ["cancel", "timeout", "close"])
def test_backoff_is_cancelled_without_starting_another_attempt(raw, context, termination) -> None:
    async def scenario() -> None:
        waiting, never = asyncio.Event(), asyncio.Event()

        async def sleep(delay):
            waiting.set()
            await never.wait()

        repository, adapter, service = components(
            raw, context, timeout=0.05 if termination == "timeout" else 5, retry_sleep=sleep,
        )

        async def fail(identifier, analyzer, config):
            raise TransientAnalysisFailure("offline")

        adapter.run = fail
        async with service:
            result = await submit(service, context, "key")
            await asyncio.wait_for(waiting.wait(), 2)
            if termination == "cancel":
                await service.cancel(result.job.job_id)
            elif termination == "close":
                await service.aclose()
            job = await asyncio.wait_for(service.wait(result.job.job_id), 2)
            assert job.status == (JobStatus.TIMED_OUT if termination == "timeout" else JobStatus.CANCELLED)
            history = await repository.attempts(job.job_id)
            assert len(history) == 1 and history[0].status == JobStatus.FAILED
            assert await service.get_report(job.job_id) is None

            assert service.summary().retries == 0

    asyncio.run(scenario())

def test_cancellation_of_running_retry_closes_only_active_attempt(raw, context) -> None:
    async def scenario() -> None:
        entered, never = asyncio.Event(), asyncio.Event()
        repository, adapter, service = components(
            raw, context, retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        )
        calls = 0

        async def flaky(identifier, analyzer, config):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TransientAnalysisFailure("offline")
            entered.set()
            await never.wait()

        adapter.run = flaky
        async with service:
            result = await submit(service, context, "key")
            await asyncio.wait_for(entered.wait(), 2)
            await service.cancel(result.job.job_id)
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
            history = await repository.attempts(result.job.job_id)
            assert [a.status for a in history] == [JobStatus.FAILED, JobStatus.CANCELLED]
            assert calls == 2

    asyncio.run(scenario())

def test_attempt_storage_failure_is_not_retried_as_analysis(raw, context, monkeypatch) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        calls = 0

        async def fail(identifier, analyzer, config):
            nonlocal calls
            calls += 1
            raise TransientAnalysisFailure("offline")

        async def unavailable(identifier, attempt_no, error):
            raise ConnectionError("attempt storage offline")

        adapter.run = fail
        monkeypatch.setattr(repository, "fail_attempt", unavailable)
        await service.__aenter__()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup):
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        with pytest.raises(ExceptionGroup):
            await service.aclose()
        assert calls == 1
        assert (await service.get(result.job.job_id)).status == JobStatus.FAILED
        history = await repository.attempts(result.job.job_id)
        assert len(history) == 1 and history[0].error_code == "execution_error"

    asyncio.run(scenario())

@pytest.mark.parametrize("after_commit", [False, True])
def test_result_save_retry_reuses_computed_report_without_new_analysis(raw, context, monkeypatch, after_commit) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(
            raw, context, retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        )
        original = repository.complete_if_running
        saved_reports = []

        async def unstable(identifier, report):
            saved_reports.append(report)
            if len(saved_reports) == 1:
                if after_commit:
                    await original(identifier, report)
                raise ConnectionError("commit acknowledgement lost")
            return await original(identifier, report)

        monkeypatch.setattr(repository, "complete_if_running", unstable)
        adapter.release.set()
        async with service:
            request = await submit(service, context, "key")
            job = await asyncio.wait_for(service.wait(request.job.job_id), 2)
            assert job.status == JobStatus.SUCCEEDED
            assert len(saved_reports) == 2 and saved_reports[0] is saved_reports[1]
            assert adapter.finished == 1
            attempt, = await repository.attempts(job.job_id)
            assert attempt.status == JobStatus.SUCCEEDED
            assert await service.get_error(job.job_id) is None
            assert service.summary().save_retries == 1 and service.summary().analysis_retries == 0

    asyncio.run(scenario())

@pytest.mark.parametrize("termination", ["cancel", "timeout", "close"])
def test_result_save_backoff_respects_cancellation_and_job_deadline(raw, context, monkeypatch, termination) -> None:
    async def scenario() -> None:
        waiting, never = asyncio.Event(), asyncio.Event()

        async def sleep(delay):
            waiting.set()
            await never.wait()

        repository, adapter, service = components(
            raw, context, timeout=0.1 if termination == "timeout" else 5, retry_sleep=sleep,
        )
        writes = 0

        async def unavailable(identifier, report):
            nonlocal writes
            writes += 1
            raise ConnectionError("database unavailable")

        monkeypatch.setattr(repository, "complete_if_running", unavailable)
        adapter.release.set()
        async with service:
            request = await submit(service, context, "key")
            await asyncio.wait_for(waiting.wait(), 2)
            if termination == "cancel":
                await service.cancel(request.job.job_id)
            elif termination == "close":
                await service.aclose()
            job = await asyncio.wait_for(service.wait(request.job.job_id), 2)
            assert job.status == (JobStatus.TIMED_OUT if termination == "timeout" else JobStatus.CANCELLED)
            assert writes == 1 and adapter.finished == 1
            assert await service.get_report(job.job_id) is None
            attempt, = await repository.attempts(job.job_id)
            assert attempt.status == job.status

    asyncio.run(scenario())

def test_invalid_report_error_does_not_expose_exception_text(raw, context, monkeypatch) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        secret = "PRIVATE_SOURCE PRIVATE_TOKEN PRIVATE_PASSWORD"

        async def invalid(identifier, report):
            raise AnalysisFailure(secret)

        monkeypatch.setattr(repository, "complete_if_running", invalid)
        adapter.release.set()
        async with service:
            request = await submit(service, context, "key")
            job = await asyncio.wait_for(service.wait(request.job.job_id), 2)
            assert job.status == JobStatus.FAILED
            error = await service.get_error(job.job_id)
            assert error.code == "invalid_report" and "PRIVATE" not in error.message
            attempt, = await repository.attempts(job.job_id)
            assert attempt.error_code == "invalid_report" and "PRIVATE" not in attempt.error_message
            assert await service.get_report(job.job_id) is None

    asyncio.run(scenario())

def test_result_save_retry_exhaustion_is_observable_and_does_not_recompute(raw, context, monkeypatch) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(
            raw, context, retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        )
        writes = 0

        async def unavailable(identifier, report):
            nonlocal writes
            writes += 1
            raise ConnectionError("database unavailable")

        monkeypatch.setattr(repository, "complete_if_running", unavailable)
        adapter.release.set()
        await service.__aenter__()
        request = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup):
            await asyncio.wait_for(service.wait(request.job.job_id), 2)
        with pytest.raises(ExceptionGroup):
            await service.aclose()
        assert writes == 3 and adapter.finished == 1
        assert (await service.get(request.job.job_id)).status == JobStatus.FAILED
        assert (await service.get_error(request.job.job_id)).code == "execution_error"
        assert await service.get_report(request.job.job_id) is None

    asyncio.run(scenario())

def test_job_journal_preserves_original_correlation_and_excludes_private_data(raw, context) -> None:
    async def scenario() -> None:
        raw["code"] = "print('PRIVATE_SOURCE')"
        raw["text"] = "PRIVATE_TEXT"
        stream = io.StringIO()
        logger = logging.Logger("isolated persistent jobs", logging.INFO)
        logger.addHandler(logging.StreamHandler(stream))
        repository, adapter, service = components(
            raw, context, journal=JobJournal(logger),
            retry_policy=RetryPolicy(initial_delay=0, max_delay=0, jitter=0),
        )
        calls = 0

        async def flaky(identifier, analyzer, config):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TransientAnalysisFailure("PRIVATE_TOKEN PRIVATE_PASSWORD")
            return repository.report

        adapter.run = flaky
        async with service:
            token = correlation_id.set("correlation-original")
            try:
                request = await submit(service, context, "PRIVATE_KEY")
            finally:
                correlation_id.reset(token)
            await asyncio.wait_for(service.wait(request.job.job_id), 2)
            repeated = await submit(service, context, "PRIVATE_KEY")
            assert not repeated.created
            summary = service.summary()
            assert summary.jobs_by_status["succeeded"] == sum(summary.jobs_by_status.values()) == 1
            assert summary.analysis_retries == summary.retries == 1
            assert summary.duration_ms >= 0
        assert "PRIVATE" not in stream.getvalue()
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        job_events = [e for e in events if e["job_id"] == request.job.job_id and e["event"] != "request_repeated"]
        assert {e["correlation_id"] for e in job_events} == {"correlation-original"}
        started = [e for e in job_events if e["event"] == "attempt_started"]
        assert [e["attempt_no"] for e in started] == [1, 2]
        assert all(e["analyzer_version"] == "1.0" for e in started)
        finished, = [e for e in job_events if e["event"] == "job_finished"]
        assert finished["status"] == "succeeded" and finished["error_code"] is None

    asyncio.run(scenario())

def test_queued_jobs_keep_their_own_correlation_when_started_by_previous_callback(raw, context) -> None:
    async def scenario() -> None:
        stream = io.StringIO()
        logger = logging.Logger("isolated queued jobs", logging.INFO)
        logger.addHandler(logging.StreamHandler(stream))
        _, adapter, service = components(raw, context, journal=JobJournal(logger))
        identifiers = {}
        async with service:
            for name in ("first", "second"):
                token = correlation_id.set("correlation-" + name)
                try:
                    result = await submit(service, context, name)
                    identifiers[result.job.job_id] = "correlation-" + name
                finally:
                    correlation_id.reset(token)
            adapter.release.set()
            await asyncio.wait_for(service.join(), 2)
            assert service.summary().jobs_by_status["succeeded"] == 2
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        started = [e for e in events if e["event"] == "job_started"]
        assert len(started) == 2
        assert all(e["correlation_id"] == identifiers[e["job_id"]] for e in started)

    asyncio.run(scenario())

@pytest.mark.parametrize("stage", ["start", "get_context"])
def test_stale_start_response_cannot_replace_cancelled_status_in_summary(raw, context, monkeypatch, stage) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        original = getattr(repository, stage)
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_start(identifier):
            snapshot = await original(identifier)
            entered.set()
            await release.wait()
            return snapshot

        monkeypatch.setattr(repository, stage, delayed_start)
        async with service:
            request = await submit(service, context, "key")
            await asyncio.wait_for(entered.wait(), 2)
            await service.cancel(request.job.job_id)
            release.set()
            assert (await asyncio.wait_for(service.wait(request.job.job_id), 2)).status == JobStatus.CANCELLED
            summary = service.summary()
            assert summary.jobs_by_status["cancelled"] == 1 and summary.jobs_by_status["running"] == 0
            assert adapter.started == []

    asyncio.run(scenario())