import asyncio
from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.analyzers import LengthAnalyzer, TemplateAnalyzer
from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.jobs.models import JobStatus
from school_lab.jobs.repository import JobError
from school_lab.jobs.requests import JobRequestService
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry
from school_lab.storage.database import open_database
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

@pytest.fixture
def postgres_url() -> str:
    return get_postgres_url()

def make_service(sessions):
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    return JobRequestService(PostgresJobRepository(sessions), registry)

def test_repeated_key_returns_same_job_in_every_status(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            service, repository = make_service(sessions), PostgresJobRepository(sessions)
            for status in JobStatus:
                key = "request-" + status.value
                first = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key=key)
                assert first.created
                identifier = first.job.job_id
                if status == JobStatus.CANCELLED:
                    await repository.transition(identifier, status)
                elif status != JobStatus.PENDING:
                    await repository.transition(identifier, JobStatus.RUNNING)
                    if status == JobStatus.SUCCEEDED:
                        await repository.complete(identifier, LengthAnalyzer().analyze(value, context))
                    elif status in (JobStatus.FAILED, JobStatus.TIMED_OUT):
                        await repository.fail(identifier, status, JobError("test_error", "Контрольный результат"))
                snapshot = await repository.get(identifier)
                repeated = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key=key)
                assert not repeated.created and repeated.job == snapshot
                assert repeated.job.status == status

    asyncio.run(scenario())

def test_same_key_with_changed_payload_conflicts_without_overwriting_job(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            submissions = PostgresSubmissionRepository(sessions)
            value = parse_submission(raw)
            other = replace(value, submission_id="sub-101", code="print(2)")
            await submissions.accept(value)
            await submissions.accept(other)
            service = make_service(sessions)
            first = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            for identifier, analyzer, config in [
                (other.submission_id, "length", context),
                (value.submission_id, "template", context),
                (value.submission_id, "length", replace(context, config_version="2")),
            ]:
                with pytest.raises(SubmissionError) as error:
                    await service.submit(identifier, analyzer, config, requested_by="student", idempotency_key="key")
                assert error.value.code == ErrorCode.CONFLICT and error.value.field == "idempotency_key"
            repeated = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            assert not repeated.created and repeated.job == first.job
            assert await submissions.get(value.submission_id) == value

    asyncio.run(scenario())

def test_new_key_after_failure_increments_attempt_and_preserves_history(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            service, repository = make_service(sessions), PostgresJobRepository(sessions)
            first = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key-1")
            await repository.transition(first.job.job_id, JobStatus.RUNNING)
            error = JobError("adapter_error", "Контрольная ошибка")
            failed = await repository.fail(first.job.job_id, JobStatus.FAILED, error)
            same = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key-1")
            assert not same.created and same.job == failed
            second = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key-2")
            assert second.created and second.job.job_id != first.job.job_id
            assert first.job.attempt_no == 1 and second.job.attempt_no == 2
            assert second.job.status == JobStatus.PENDING
            assert await repository.get(first.job.job_id) == failed
            assert await repository.get_error(first.job.job_id) == error
            assert await repository.get_report(first.job.job_id) is None

    asyncio.run(scenario())

def test_key_is_scoped_to_requesting_principal(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            service = make_service(sessions)
            first = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            second = await service.submit(value.submission_id, "length", context, requested_by="teacher", idempotency_key="key")
            assert first.created and second.created and first.job.job_id != second.job.job_id
            repeated = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            assert repeated.job == first.job and not repeated.created

    asyncio.run(scenario())

def test_attempt_numbers_are_separate_for_analyzer_and_configuration(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            service = make_service(sessions)
            for i, (analyzer, config, expected) in enumerate([
                ("length", context, 1), ("length", replace(context, config_version="2"), 1),
                ("template", context, 1), ("length", context, 2),
            ]):
                result = await service.submit(value.submission_id, analyzer, config, requested_by="student", idempotency_key=f"key-{i}")
                assert result.created and result.job.attempt_no == expected

    asyncio.run(scenario())

def test_repeated_key_is_read_from_new_engine(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, schema):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            first = await make_service(sessions).submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            async with open_database(postgres_url) as reopened:
                engine = reopened.engine.execution_options(schema_translate_map={None: schema})
                new_sessions = async_sessionmaker(engine, expire_on_commit=False)
                repeated = await make_service(new_sessions).submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
                assert not repeated.created and repeated.job == first.job

    asyncio.run(scenario())

def test_invalid_request_does_not_consume_key_or_attempt_number(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            value = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(value)
            service = make_service(sessions)
            with pytest.raises(KeyError):
                await service.submit("missing", "length", context, requested_by="student", idempotency_key="key")
            wrong = replace(context, assignment=replace(context.assignment, assignment_id="other"))
            with pytest.raises(AnalysisFailure):
                await service.submit(value.submission_id, "length", wrong, requested_by="student", idempotency_key="key")
            result = await service.submit(value.submission_id, "length", context, requested_by="student", idempotency_key="key")
            assert result.created and result.job.attempt_no == 1

    asyncio.run(scenario())