import asyncio
import threading
from dataclasses import replace
from uuid import uuid4

import pytest

from job_helpers import ControlledJobAdapter
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.analyzers import LengthAnalyzer
from school_lab.jobs.executor import QueueFullError
from school_lab.jobs.models import JobStatus
from school_lab.jobs.repository import JobError
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.storage.app import build_persistent_application
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

@pytest.fixture
def postgres_url() -> str:
    return get_postgres_url()

class FreshReportAdapter(ControlledJobAdapter):
    async def run(self, submission_id, analyzer_name, context):
        report = await super().run(submission_id, analyzer_name, context)
        return replace(report, report_id=str(uuid4()))

def test_stored_analysis_and_repeat_after_new_application(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            async with build_persistent_application(sessions) as app:
                await app.submissions.accept(value)
                result = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
                assert (await asyncio.wait_for(app.service.wait(result.job.job_id), 10)).status == JobStatus.SUCCEEDED
                report = await app.service.get_report(result.job.job_id)
                assert report.submission_hash == result.job.submission_hash
                assert await app.submissions.get(value.submission_id) == value
            probe = FreshReportAdapter(report)
            async with build_persistent_application(sessions, adapter=probe) as reopened:
                repeated = await reopened.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
                assert not repeated.created and repeated.job.job_id == result.job.job_id
                assert await reopened.service.get_report(result.job.job_id) == report
                assert probe.started == []

    asyncio.run(scenario())

def test_twenty_stored_jobs_respect_limit_and_rejection_does_not_consume_key(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            values = [parse_submission({**raw, "submission_id": f"sub-{i}"}) for i in range(20)]
            reports = {s.submission_id: LengthAnalyzer().analyze(s, context) for s in values}
            adapter = ControlledJobAdapter(reports[values[0].submission_id], reports=reports)
            adapter.errors.add(values[0].submission_id)
            async with build_persistent_application(sessions, adapter=adapter, queue_limit=17) as app:
                for value in values:
                    await app.submissions.accept(value)
                jobs = [await app.service.submit(v.submission_id, "length", context, requested_by="student", idempotency_key=f"key-{i}")
                        for i, v in enumerate(values)]
                await asyncio.wait_for(adapter.wait_started(3), 10)
                assert adapter.active == adapter.peak_active == 3
                duplicate = await app.service.submit(values[0].submission_id, "length", context, requested_by="student", idempotency_key="key-0")
                assert not duplicate.created and duplicate.job.job_id == jobs[0].job.job_id
                with pytest.raises(QueueFullError):
                    await app.service.submit(values[0].submission_id, "length", context, requested_by="student", idempotency_key="overflow")
                adapter.release.set()
                await asyncio.wait_for(app.service.join(), 10)
                assert adapter.finished == 20 and adapter.peak_active == 3
                for result in jobs:
                    expected = JobStatus.FAILED if result.job.submission_id == values[0].submission_id else JobStatus.SUCCEEDED
                    assert (await app.service.get(result.job.job_id)).status == expected
                assert (await app.service.get_error(jobs[0].job.job_id)).code == "adapter_error"
            async with build_persistent_application(sessions) as reopened:
                accepted = await reopened.service.submit(values[0].submission_id, "length", context, requested_by="student", idempotency_key="overflow")
                assert accepted.created and accepted.job.attempt_no == 2
                assert (await asyncio.wait_for(reopened.service.wait(accepted.job.job_id), 10)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

@pytest.mark.parametrize("termination", ["cancel", "timeout"])
def test_stored_thread_terminal_status_precedes_slot_release(postgres_url: str, raw: dict, context, monkeypatch, termination: str) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            started, expired = asyncio.Event(), asyncio.Event()
            release = threading.Event()
            loop = asyncio.get_running_loop()
            original_stop = PostgresJobRepository.stop

            async def observed_stop(self, identifier, status, error=None):
                result = await original_stop(self, identifier, status, error)
                if result.status == JobStatus.TIMED_OUT:
                    expired.set()
                return result

            monkeypatch.setattr(PostgresJobRepository, "stop", observed_stop)

            class BlockingAnalyzer(LengthAnalyzer):
                def analyze(self, value, config):
                    loop.call_soon_threadsafe(started.set)
                    if not release.wait(10):
                        raise TimeoutError("Тест не освободил поток")
                    return super().analyze(value, config)

            registry = AnalyzerRegistry()
            registry.register("length", BlockingAnalyzer)
            timeout = 0.2 if termination == "timeout" else 5
            async with build_persistent_application(sessions, registry=registry, concurrency_limit=1,
                                                    queue_limit=1, job_timeout=timeout) as app:
                value = parse_submission(raw)
                await app.submissions.accept(value)
                first = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="first")
                try:
                    await asyncio.wait_for(started.wait(), 5)
                    second = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="second")
                    if termination == "cancel":
                        terminal = await app.service.cancel(first.job.job_id)
                        assert terminal.status == JobStatus.CANCELLED
                    else:
                        await asyncio.wait_for(expired.wait(), 5)
                        terminal = await app.service.get(first.job.job_id)
                        assert terminal.status == JobStatus.TIMED_OUT
                    assert (await app.service.get(second.job.job_id)).status == JobStatus.PENDING
                    assert await app.service.get_report(first.job.job_id) is None
                    with pytest.raises(QueueFullError):
                        await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="third")
                finally:
                    release.set()
                await asyncio.wait_for(app.service.join(), 10)
                assert await app.service.get(first.job.job_id) == terminal
                assert await app.service.get_report(first.job.job_id) is None
                assert (await app.service.get(second.job.job_id)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_startup_marks_interrupted_attempts_without_rerunning_them(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            pending = await repository.request(value.submission_id, "length", context, requested_by="student", idempotency_key="pending")
            running = await repository.request(value.submission_id, "length", context, requested_by="student", idempotency_key="running")
            await repository.transition(running.job.job_id, JobStatus.RUNNING)
            adapter = FreshReportAdapter(LengthAnalyzer().analyze(value, context))
            adapter.release.set()
            async with build_persistent_application(sessions, adapter=adapter) as app:
                assert (await app.service.get(pending.job.job_id)).status == JobStatus.CANCELLED
                assert (await app.service.get(running.job.job_id)).status == JobStatus.FAILED
                for old in (pending, running):
                    assert (await app.service.get_error(old.job.job_id)).code == "interrupted"
                old_key = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="running")
                assert not old_key.created and old_key.job.status == JobStatus.FAILED
                assert adapter.started == []
                retry = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="retry")
                assert retry.created and retry.job.attempt_no == 3
                assert (await asyncio.wait_for(app.service.wait(retry.job.job_id), 10)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_failed_stored_analysis_preserves_history_on_retry(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            adapter = FreshReportAdapter(LengthAnalyzer().analyze(value, context), mode="error")
            adapter.release.set()
            async with build_persistent_application(sessions, adapter=adapter) as app:
                await app.submissions.accept(value)
                first = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="first")
                assert (await asyncio.wait_for(app.service.wait(first.job.job_id), 10)).status == JobStatus.FAILED
                error = await app.service.get_error(first.job.job_id)
                assert error.code == "adapter_error"
                adapter.mode = "success"
                second = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="second")
                assert second.job.attempt_no == 2
                assert (await asyncio.wait_for(app.service.wait(second.job.job_id), 10)).status == JobStatus.SUCCEEDED
                assert await app.service.get_error(first.job.job_id) == error
                assert await app.service.get_report(first.job.job_id) is None
                assert await app.service.get_report(second.job.job_id) is not None

    asyncio.run(scenario())

def test_late_completion_cannot_overwrite_stored_cancellation(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            requested = await repository.request(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            await repository.start(requested.job.job_id)
            cancelled = await repository.stop(requested.job.job_id, JobStatus.CANCELLED)
            report = LengthAnalyzer().analyze(value, context)
            assert await repository.complete_if_running(requested.job.job_id, report) == cancelled
            assert await repository.stop(requested.job.job_id, JobStatus.FAILED, JobError("late", "late")) == cancelled
            assert await repository.get_report(requested.job.job_id) is None
            assert await repository.get_error(requested.job.job_id) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("after_start", [False, True])
def test_stored_start_failure_is_finished_without_invalid_transition(postgres_url: str, raw: dict, context, monkeypatch, after_start: bool) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            original_start = PostgresJobRepository.start

            async def broken_start(self, identifier):
                if after_start:
                    await original_start(self, identifier)
                raise RuntimeError("start failure")

            monkeypatch.setattr(PostgresJobRepository, "start", broken_start)
            value = parse_submission(raw)
            adapter = FreshReportAdapter(LengthAnalyzer().analyze(value, context))
            with pytest.raises(ExceptionGroup):
                async with build_persistent_application(sessions, adapter=adapter) as app:
                    await app.submissions.accept(value)
                    result = await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
                    with pytest.raises(ExceptionGroup) as failure:
                        await asyncio.wait_for(app.service.wait(result.job.job_id), 10)
                    assert len(failure.value.exceptions) == 1
                    assert failure.value.exceptions[0].code == "unexpected_error"
                    job = await app.service.get(result.job.job_id)
                    assert job.status == (JobStatus.FAILED if after_start else JobStatus.CANCELLED)
                    assert (job.started_at is not None) == after_start
                    assert job.finished_at is not None
                    assert (await app.service.get_error(job.job_id)).code == "execution_error"
                    assert await app.service.get_report(job.job_id) is None
                    assert adapter.started == []

    asyncio.run(scenario())


def test_recording_execution_error_keeps_terminal_status_report_and_error(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            for status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT):
                result = await repository.request(value.submission_id, "length", context, requested_by="student", idempotency_key=status.value)
                identifier = result.job.job_id
                if status != JobStatus.CANCELLED:
                    await repository.start(identifier)
                if status == JobStatus.SUCCEEDED:
                    await repository.complete(identifier, LengthAnalyzer().analyze(value, context))
                else:
                    await repository.stop(identifier, status, JobError("original", "Исходная причина"))
                snapshot = await repository.get(identifier)
                report, error = await repository.get_report(identifier), await repository.get_error(identifier)
                assert await repository.record_execution_error(identifier, JobError("execution_error", "Поздняя ошибка")) == snapshot
                assert await repository.get_report(identifier) == report
                assert await repository.get_error(identifier) == error

    asyncio.run(scenario())