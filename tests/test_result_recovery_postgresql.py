import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure
from school_lab.jobs.models import JobStatus
from school_lab.jobs.retry import RetryPolicy
from school_lab.parser import parse_submission
from school_lab.storage.app import build_persistent_application
from school_lab.storage.models import AnalysisReportRow
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

class CountingAdapter:
    def __init__(self, report):
        self.report = report
        self.calls = 0

    async def run(self, identifier, analyzer, context):
        self.calls += 1
        return self.report

def immediate_policy():
    return RetryPolicy(initial_delay=0, max_delay=0, jitter=0)

def test_commit_failure_rolls_back_then_saves_without_reanalysis(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            report = LengthAnalyzer().analyze(value, context)
            adapter = CountingAdapter(report)
            writes = []

            def fail_first_commit(session):
                reports = [r for r in session.new if isinstance(r, AnalysisReportRow)]
                if reports:
                    writes.append(reports[0].report_id)
                    if len(writes) == 1:
                        raise OperationalError(None, None, ConnectionError("controlled commit failure"),
                                               connection_invalidated=True)

            event.listen(Session, "before_commit", fail_first_commit)
            try:
                async with build_persistent_application(sessions, adapter=adapter, retry_policy=immediate_policy()) as app:
                    await app.submissions.accept(value)
                    request = await app.service.submit(value.submission_id, "length", context,
                                                       requested_by="user", idempotency_key="key")
                    job = await asyncio.wait_for(app.service.wait(request.job.job_id), 10)
                    assert job.status == JobStatus.SUCCEEDED
                    assert writes == [report.report_id, report.report_id] and adapter.calls == 1
                    assert await app.service.get_report(job.job_id) == report
                    history = await app.repository.attempts(job.job_id)
                    assert len(history) == 1 and history[0].status == JobStatus.SUCCEEDED
                    assert await app.service.get_error(job.job_id) is None
            finally:
                event.remove(Session, "before_commit", fail_first_commit)

    asyncio.run(scenario())

def test_lost_commit_acknowledgement_reuses_saved_report(raw, context, monkeypatch) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            report = LengthAnalyzer().analyze(value, context)
            adapter = CountingAdapter(report)
            complete = PostgresJobRepository.complete_if_running
            writes = []

            async def lose_first_ack(self, identifier, result):
                job = await complete(self, identifier, result)
                writes.append(result)
                if len(writes) == 1:
                    raise OperationalError(None, None, ConnectionError("lost acknowledgement"), connection_invalidated=True)
                return job

            monkeypatch.setattr(PostgresJobRepository, "complete_if_running", lose_first_ack)
            async with build_persistent_application(sessions, adapter=adapter, retry_policy=immediate_policy()) as app:
                await app.submissions.accept(value)
                request = await app.service.submit(value.submission_id, "length", context,
                                                   requested_by="user", idempotency_key="key")
                job = await asyncio.wait_for(app.service.wait(request.job.job_id), 10)
                assert job.status == JobStatus.SUCCEEDED and adapter.calls == 1
                assert len(writes) == 2 and writes[0] is writes[1]
                assert await app.service.get_report(job.job_id) == report
                assert len(await app.repository.reports_for_submission(value.submission_id)) == 1
                assert len(await app.repository.attempts(job.job_id)) == 1
                assert await app.service.get_error(job.job_id) is None

    asyncio.run(scenario())

def test_repeated_result_save_returns_original_canonical_report(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            repository = PostgresJobRepository(sessions)
            request = await repository.request(value.submission_id, "length", context,
                                               requested_by="user", idempotency_key="key")
            identifier = request.job.job_id
            await repository.start(identifier)
            await repository.begin_attempt(identifier, 1)
            report = LengthAnalyzer().analyze(value, context)
            job = await repository.complete(identifier, report)
            history = await repository.attempts(identifier)
            another = replace(report, report_id=str(uuid4()))
            assert await repository.complete(identifier, another) == job
            assert await repository.complete_if_running(identifier, another) == job
            assert await repository.get_report(identifier) == report
            assert await repository.attempts(identifier) == history
            assert len(await repository.reports_for_submission(value.submission_id)) == 1

    asyncio.run(scenario())

def test_invalid_report_diagnostic_does_not_store_exception_text(raw, context, monkeypatch) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            adapter = CountingAdapter(LengthAnalyzer().analyze(value, context))

            def invalid(*args):
                raise AnalysisFailure("PRIVATE_CODE PRIVATE_TOKEN PRIVATE_PASSWORD")

            monkeypatch.setattr("school_lab.storage.repositories.validate_report", invalid)
            async with build_persistent_application(sessions, adapter=adapter) as app:
                await app.submissions.accept(value)
                request = await app.service.submit(value.submission_id, "length", context,
                                                   requested_by="user", idempotency_key="key")
                job = await asyncio.wait_for(app.service.wait(request.job.job_id), 10)
                assert job.status == JobStatus.FAILED and adapter.calls == 1
                error = await app.service.get_error(job.job_id)
                assert error.code == "invalid_report" and "PRIVATE" not in error.message
                attempt, = await app.repository.attempts(job.job_id)
                assert attempt.error_code == "invalid_report" and "PRIVATE" not in attempt.error_message
                assert await app.service.get_report(job.job_id) is None

    asyncio.run(scenario())