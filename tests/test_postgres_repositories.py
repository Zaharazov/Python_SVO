import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure, SubmissionError, ErrorCode
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.repository import JobError
from school_lab.parser import parse_submission
from school_lab.storage.database import open_database
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

@pytest.fixture
def postgres_url() -> str:
    value = os.environ.get("TEST_DATABASE_URL")
    if not value:
        pytest.skip("Для проверки PostgreSQL нужен TEST_DATABASE_URL")
    return value

@asynccontextmanager
async def isolated_storage(url):
    schema = "test_repositories_" + uuid4().hex
    async with open_database(url) as database:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            engine = database.engine.execution_options(schema_translate_map={None: schema})
            async with engine.begin() as connection:
                await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                config = Config(str(Path(__file__).parent.parent / "alembic.ini"))

                def upgrade(sync_connection):
                    config.attributes["connection"] = sync_connection
                    command.upgrade(config, "head")

                await connection.run_sync(upgrade)
            yield async_sessionmaker(engine, expire_on_commit=False), schema
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

def make_job(submission, context, identifier="job-1", attempt=1):
    return AnalysisJob(
        identifier, submission.submission_id, submission_hash(submission), "length",
        stable_hash(context.config_payload()), attempt_no=attempt,
    )

def test_postgres_submission_duplicate_and_conflict_preserve_original(postgres_url: str, raw: dict) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            repository = PostgresSubmissionRepository(sessions)
            original = parse_submission(raw)
            assert (await repository.accept(original)).status == "accepted"
            assert (await repository.accept(original)).status == "duplicate"
            with pytest.raises(SubmissionError) as error:
                await repository.accept(replace(original, code="print(2)"))
            assert error.value.code == ErrorCode.CONFLICT
            assert await repository.get(original.submission_id) == original
            assert await repository.get("missing") is None
            assert await asyncio.gather(repository.get(original.submission_id), repository.get(original.submission_id)) == [original, original]

    asyncio.run(scenario())

def test_postgres_report_and_history_survive_new_engine(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, schema):
            submissions, jobs = PostgresSubmissionRepository(sessions), PostgresJobRepository(sessions)
            original = parse_submission(raw)
            await submissions.accept(original)
            job = make_job(original, context)
            await jobs.add(job, context, requested_by="student-100", idempotency_key="request-1")
            with pytest.raises(ValueError, match="complete"):
                await jobs.transition(job.job_id, JobStatus.SUCCEEDED)
            assert await jobs.get(job.job_id) == job
            running = await jobs.transition(job.job_id, JobStatus.RUNNING)
            report = LengthAnalyzer().analyze(original, context)
            with pytest.raises(AnalysisFailure):
                await jobs.complete(job.job_id, replace(report, submission_hash="wrong"))
            assert await jobs.get(job.job_id) == running
            succeeded = await jobs.complete(job.job_id, report)
            assert succeeded.status == JobStatus.SUCCEEDED
            assert await jobs.get_error(job.job_id) is None
            async with open_database(postgres_url) as reopened:
                engine = reopened.engine.execution_options(schema_translate_map={None: schema})
                new_sessions = async_sessionmaker(engine, expire_on_commit=False)
                reader = PostgresJobRepository(new_sessions)
                assert await reader.get(job.job_id) == succeeded
                assert await reader.get_report(job.job_id) == report
                assert await reader.reports_for_submission(original.submission_id) == [report]
                assert await PostgresSubmissionRepository(new_sessions).get(original.submission_id) == original

    asyncio.run(scenario())

def test_postgres_failed_report_insert_rolls_back_succeeded(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            submissions, jobs = PostgresSubmissionRepository(sessions), PostgresJobRepository(sessions)
            original = parse_submission(raw)
            await submissions.accept(original)
            first = make_job(original, context)
            second = make_job(original, context, "job-2", 2)
            for job, key in [(first, "key-1"), (second, "key-2")]:
                await jobs.add(job, context, requested_by="student-100", idempotency_key=key)
                await jobs.transition(job.job_id, JobStatus.RUNNING)
            report = LengthAnalyzer().analyze(original, context)
            await jobs.complete(first.job_id, report)
            with pytest.raises(IntegrityError):
                await jobs.complete(second.job_id, report)
            assert (await jobs.get(second.job_id)).status == JobStatus.RUNNING
            assert await jobs.get_report(second.job_id) is None
            assert await jobs.get_report(first.job_id) == report
            error = JobError("adapter_error", "Контрольная ошибка")
            failed = await jobs.fail(second.job_id, JobStatus.FAILED, error)
            assert failed.status == JobStatus.FAILED
            assert await jobs.get_error(second.job_id) == error
            with pytest.raises(ValueError):
                await jobs.complete(second.job_id, replace(report, report_id="late-report"))
            assert await jobs.get_report(second.job_id) is None

    asyncio.run(scenario())

def test_postgres_rejects_finished_job_insertion_and_wrong_snapshot(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            original = parse_submission(raw)
            await PostgresSubmissionRepository(sessions).accept(original)
            repository = PostgresJobRepository(sessions)
            job = make_job(original, context)
            finished = job.transition(JobStatus.RUNNING).transition(JobStatus.SUCCEEDED)
            with pytest.raises(ValueError):
                await repository.add(finished, context, requested_by="student", idempotency_key="key")
            with pytest.raises(ValueError):
                await repository.add(replace(job, submission_hash="wrong"), context, requested_by="student", idempotency_key="key")
            assert await repository.get(job.job_id) is None
            assert await repository.get("missing") is None

    asyncio.run(scenario())