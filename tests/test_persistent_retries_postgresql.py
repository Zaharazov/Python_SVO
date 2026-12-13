import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.jobs.failures import TransientAnalysisFailure
from school_lab.jobs.models import JobStatus
from school_lab.jobs.repository import JobError
from school_lab.jobs.retry import RetryPolicy
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.storage.app import build_persistent_application
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

@pytest.fixture
def postgres_url() -> str:
    return get_postgres_url()

class FlakyAdapter:
    def __init__(self, report, errors=()) -> None:
        self.report = report
        self.errors = list(errors)
        self.calls = 0

    async def run(self, submission_id, analyzer_name, context):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return replace(self.report, report_id=str(uuid4()))

def immediate_policy(max_attempts=3):
    return RetryPolicy(max_attempts=max_attempts, initial_delay=0, max_delay=0, jitter=0)

async def submit(app, value, context, key):
    return await app.service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key=key)

def test_postgres_retries_preserve_history_and_repeated_key_after_restart(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            adapter = FlakyAdapter(LengthAnalyzer().analyze(value, context), [
                TransientAnalysisFailure("offline"), ConnectionError("offline"),
            ])
            async with build_persistent_application(sessions, adapter=adapter, retry_policy=immediate_policy()) as app:
                await app.submissions.accept(value)
                requested = await submit(app, value, context, "key")
                job = await asyncio.wait_for(app.service.wait(requested.job.job_id), 10)
                assert job.status == JobStatus.SUCCEEDED and adapter.calls == 3
                history = await app.repository.attempts(job.job_id)
                assert [a.attempt_no for a in history] == [1, 2, 3]
                assert [a.status for a in history] == [JobStatus.FAILED, JobStatus.FAILED, JobStatus.SUCCEEDED]
                assert [a.error_code for a in history] == ["dependency_unavailable", "dependency_unavailable", None]
                assert all(a.finished_at >= a.started_at for a in history)
                assert len(await app.repository.reports_for_submission(value.submission_id)) == 1
                report = await app.service.get_report(job.job_id)
            async with build_persistent_application(sessions, adapter=adapter) as reopened:
                repeated = await submit(reopened, value, context, "key")
                assert not repeated.created and repeated.job.job_id == job.job_id
                assert await reopened.repository.attempts(job.job_id) == history
                assert await reopened.service.get_report(job.job_id) == report
                assert await reopened.service.get_error(job.job_id) is None
                assert adapter.calls == 3

    asyncio.run(scenario())

def test_postgres_retries_sync_analyzer_through_default_thread_adapter(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            calls = 0

            class FlakyLengthAnalyzer(LengthAnalyzer):
                def analyze(self, value, config):
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        raise TransientAnalysisFailure("offline")
                    return super().analyze(value, config)

            registry = AnalyzerRegistry()
            registry.register("length", FlakyLengthAnalyzer)
            value = parse_submission(raw)
            async with build_persistent_application(sessions, registry=registry, retry_policy=immediate_policy()) as app:
                await app.submissions.accept(value)
                requested = await submit(app, value, context, "key")
                job = await asyncio.wait_for(app.service.wait(requested.job.job_id), 10)
                assert job.status == JobStatus.SUCCEEDED and calls == 2
                assert [a.status for a in await app.repository.attempts(job.job_id)] == [
                    JobStatus.FAILED, JobStatus.SUCCEEDED,
                ]

    asyncio.run(scenario())

@pytest.mark.parametrize("error", [
    AnalysisFailure("invalid report"), SyntaxError("invalid Python"),
    SubmissionError(ErrorCode.SCHEMA_ERROR, "code", "invalid schema"),
])
def test_postgres_permanent_failure_is_not_retried(postgres_url, raw, context, error) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            adapter = FlakyAdapter(LengthAnalyzer().analyze(value, context), [error])
            async with build_persistent_application(sessions, adapter=adapter, retry_policy=immediate_policy()) as app:
                await app.submissions.accept(value)
                requested = await submit(app, value, context, "key")
                job = await asyncio.wait_for(app.service.wait(requested.job.job_id), 10)
                assert job.status == JobStatus.FAILED and adapter.calls == 1
                history = await app.repository.attempts(job.job_id)
                assert len(history) == 1 and history[0].status == JobStatus.FAILED
                assert await app.service.get_report(job.job_id) is None

    asyncio.run(scenario())

def test_postgres_exhaustion_and_new_key_preserve_previous_attempts(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            adapter = FlakyAdapter(LengthAnalyzer().analyze(value, context), [
                TransientAnalysisFailure("offline") for _ in range(3)
            ])
            async with build_persistent_application(sessions, adapter=adapter, retry_policy=immediate_policy()) as app:
                await app.submissions.accept(value)
                first = await submit(app, value, context, "first")
                job = await asyncio.wait_for(app.service.wait(first.job.job_id), 10)
                assert job.status == JobStatus.FAILED and adapter.calls == 3
                history = await app.repository.attempts(job.job_id)
                assert len(history) == 3 and all(a.status == JobStatus.FAILED for a in history)
                assert (await app.service.get_error(job.job_id)).code == "dependency_unavailable"
                repeated = await submit(app, value, context, "first")
                assert not repeated.created and adapter.calls == 3
                second = await submit(app, value, context, "second")
                assert second.job.job_id != first.job.job_id and second.job.attempt_no == 2
                assert (await asyncio.wait_for(app.service.wait(second.job.job_id), 10)).status == JobStatus.SUCCEEDED
                assert await app.repository.attempts(first.job.job_id) == history
                assert len(await app.repository.attempts(second.job.job_id)) == 1
                assert await app.service.get_report(first.job.job_id) is None
                assert await app.service.get_report(second.job.job_id) is not None

    asyncio.run(scenario())

def test_postgres_cancelled_attempt_cannot_be_overwritten_by_late_failure_or_result(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            request = await repository.request(value.submission_id, "length", context,
                                               requested_by="student", idempotency_key="key")
            identifier = request.job.job_id
            await repository.start(identifier)
            assert await repository.begin_attempt(identifier, 1)
            error = JobError("dependency_unavailable", "offline")
            await repository.fail_attempt(identifier, 1, error)
            assert await repository.begin_attempt(identifier, 2)
            cancelled = await repository.stop(identifier, JobStatus.CANCELLED)
            history = await repository.attempts(identifier)
            assert [a.status for a in history] == [JobStatus.FAILED, JobStatus.CANCELLED]
            await repository.fail_attempt(identifier, 2, error)
            await repository.complete_if_running(identifier, LengthAnalyzer().analyze(value, context))
            assert not await repository.begin_attempt(identifier, 3)
            assert await repository.get(identifier) == cancelled
            assert await repository.attempts(identifier) == history
            assert await repository.get_report(identifier) is None

    asyncio.run(scenario())

def test_postgres_report_failure_rolls_back_job_and_attempt_success(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            report = LengthAnalyzer().analyze(value, context)
            identifiers = []
            for key in ("first", "second"):
                request = await repository.request(value.submission_id, "length", context,
                                                   requested_by="student", idempotency_key=key)
                identifiers.append(request.job.job_id)
                await repository.start(request.job.job_id)
                await repository.begin_attempt(request.job.job_id, 1)
            await repository.complete(identifiers[0], report)
            with pytest.raises(IntegrityError):
                await repository.complete(identifiers[1], report)
            assert (await repository.get(identifiers[1])).status == JobStatus.RUNNING
            attempt, = await repository.attempts(identifiers[1])
            assert attempt.status == JobStatus.RUNNING and attempt.finished_at is None
            assert await repository.get_report(identifiers[1]) is None
            await repository.complete(identifiers[1], replace(report, report_id=str(uuid4())))
            assert (await repository.attempts(identifiers[1]))[0].status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_postgres_recovery_preserves_failed_attempt_and_closes_active_attempt(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            request = await repository.request(value.submission_id, "length", context,
                                               requested_by="student", idempotency_key="key")
            identifier = request.job.job_id
            await repository.start(identifier)
            await repository.begin_attempt(identifier, 1)
            await repository.fail_attempt(identifier, 1, JobError("dependency_unavailable", "offline"))
            previous, = await repository.attempts(identifier)
            await repository.begin_attempt(identifier, 2)
            await repository.recover_interrupted()
            history = await repository.attempts(identifier)
            assert history[0] == previous
            assert history[1].status == JobStatus.FAILED and history[1].error_code == "interrupted"
            assert history[1].finished_at is not None
            assert (await repository.get(identifier)).status == JobStatus.FAILED
            await repository.recover_interrupted()
            assert await repository.attempts(identifier) == history

    asyncio.run(scenario())

def test_postgres_attempt_history_rejects_overwrite_and_parallel_attempt(postgres_url, raw, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            request = await repository.request(value.submission_id, "length", context,
                                               requested_by="student", idempotency_key="key")
            identifier = request.job.job_id
            await repository.start(identifier)
            await repository.begin_attempt(identifier, 1)
            for number in (1, 2, 3):
                with pytest.raises(ValueError):
                    await repository.begin_attempt(identifier, number)
            await repository.fail_attempt(identifier, 1, JobError("dependency_unavailable", "offline"))
            first, = await repository.attempts(identifier)
            with pytest.raises(ValueError):
                await repository.begin_attempt(identifier, 1)
            await repository.fail_attempt(identifier, 1, JobError("changed", "changed"))
            assert (await repository.attempts(identifier)) == [first]
            assert await repository.begin_attempt(identifier, 2)

    asyncio.run(scenario())