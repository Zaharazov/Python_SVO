import asyncio
import io
import json
import logging
from uuid import UUID

from sqlalchemy.exc import OperationalError

from api_helpers import api_client, auth_configuration
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.api.routes import ApiRuntime
from school_lab.app import build_application
from school_lab.jobs.models import JobStatus
from school_lab.jobs.persistent import PersistentJobService
from school_lab.jobs.repository import JobError
from school_lab.jobs.retry import RetryPolicy
from school_lab.jobs.telemetry import JobJournal
from school_lab.parser import parse_submission
from school_lab.storage.app import build_persistent_application
from school_lab.storage.repositories import PostgresJobRepository, PostgresSubmissionRepository

def journal_output():
    stream = io.StringIO()
    logger = logging.Logger("isolated postgres jobs", logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    return JobJournal(logger), stream

def test_http_job_logs_keep_correlation_without_source_or_auth_secrets(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            raw["code"] = "print('PRIVATE_SOURCE')"
            raw["text"] = "PRIVATE_TEXT"
            auth, headers = auth_configuration()
            journal, stream = journal_output()
            async with build_persistent_application(sessions) as app:
                app.service.journal = journal
                runtime = ApiRuntime(app.submissions, app.repository, app.service,
                                     auth, {context.assignment.assignment_id: context.assignment})
                async with api_client(runtime) as (client, _):
                    accepted = await client.post("/submissions", json=raw, headers=headers["student"])
                    assert accepted.status_code == 201
                    response = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                                 headers={**headers["student"], "Idempotency-Key": "PRIVATE_KEY",
                                                          "X-Correlation-ID": "PRIVATE_TOKEN"})
                    assert response.status_code == 202
                    identifier = response.json()["job_id"]
                    correlation = response.headers["X-Correlation-ID"]
                    assert str(UUID(correlation)) == correlation
                    assert correlation != accepted.headers["X-Correlation-ID"]
                    assert (await asyncio.wait_for(app.service.wait(identifier), 10)).status == JobStatus.SUCCEEDED
                    summary = app.service.summary()
                    assert summary.jobs_by_status["succeeded"] == sum(summary.jobs_by_status.values()) == 1
                    assert summary.retries == 0 and summary.duration_ms >= 0
            output = stream.getvalue()
            assert "PRIVATE" not in output
            for credentials in headers.values():
                assert credentials["Authorization"].split()[1] not in output
            events = [json.loads(line) for line in output.splitlines()]
            related = [e for e in events if e["job_id"] == identifier]
            assert related and {e["correlation_id"] for e in related} == {correlation}
            finished, = [e for e in related if e["event"] == "job_finished"]
            assert finished["status"] == "succeeded" and finished["attempt_no"] == 1
            assert finished["analyzer_version"] == "1.0" and finished["error_code"] is None
            assert any(e["event"] == "summary" and e["summary"]["scope"] == "jobs_created_in_current_process" for e in events)

    asyncio.run(scenario())

def test_recovery_logs_identify_interrupted_jobs_without_old_error_messages(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            repository = PostgresJobRepository(sessions)
            await PostgresSubmissionRepository(sessions).accept(value)
            running = await repository.request(value.submission_id, "length", context,
                                               requested_by="user", idempotency_key="running")
            queued = await repository.request(value.submission_id, "length", context,
                                              requested_by="user", idempotency_key="queued")
            await repository.start(running.job.job_id)
            await repository.begin_attempt(running.job.job_id, 1)
            await repository.fail_attempt(running.job.job_id, 1, JobError("dependency_unavailable", "PRIVATE_ROW_TOKEN"))
            await repository.begin_attempt(running.job.job_id, 2)
            journal, stream = journal_output()

            class UnusedAdapter:
                async def run(self, identifier, analyzer, config):
                    raise AssertionError("recovery must not run analysis")

            async with PersistentJobService(
                repository, UnusedAdapter(), build_application().analysis_service.registry,
                concurrency_limit=1, queue_limit=1, job_timeout=5, journal=journal,
            ) as service:
                assert sum(service.summary().jobs_by_status.values()) == 0
                assert service.summary().scope == "jobs_created_in_current_process"
                assert (await service.get(running.job.job_id)).status == JobStatus.FAILED
                assert (await service.get(queued.job.job_id)).status == JobStatus.CANCELLED
            output = stream.getvalue()
            assert "PRIVATE" not in output
            events = [json.loads(line) for line in output.splitlines()]
            recovered = {e["job_id"]: e for e in events if e["event"] == "job_recovered"}
            assert set(recovered) == {running.job.job_id, queued.job.job_id}
            assert recovered[running.job.job_id]["attempt_no"] == 2
            assert recovered[queued.job.job_id]["attempt_no"] == 0
            assert all(e["error_code"] == "interrupted" for e in recovered.values())

    asyncio.run(scenario())

def test_commit_retry_logs_safe_error_code_and_separate_save_counter(raw, context, monkeypatch) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            journal, stream = journal_output()
            complete = PostgresJobRepository.complete_if_running
            calls = 0

            async def lost_ack(self, identifier, report):
                nonlocal calls
                calls += 1
                result = await complete(self, identifier, report)
                if calls == 1:
                    raise OperationalError("PRIVATE_STATEMENT", {"token": "PRIVATE_TOKEN"},
                                           ConnectionError("PRIVATE_PASSWORD"), connection_invalidated=True)
                return result

            monkeypatch.setattr(PostgresJobRepository, "complete_if_running", lost_ack)
            policy = RetryPolicy(initial_delay=0, max_delay=0, jitter=0)
            async with build_persistent_application(sessions, retry_policy=policy) as app:
                app.service.journal = journal
                await app.submissions.accept(value)
                request = await app.service.submit(value.submission_id, "length", context,
                                                   requested_by="user", idempotency_key="key")
                job = await asyncio.wait_for(app.service.wait(request.job.job_id), 10)
                assert job.status == JobStatus.SUCCEEDED
                assert len(await app.repository.attempts(job.job_id)) == 1
                summary = app.service.summary()
                assert summary.save_retries == summary.retries == 1 and summary.analysis_retries == 0
            output = stream.getvalue()
            assert "PRIVATE" not in output
            events = [json.loads(line) for line in output.splitlines()]
            retried, = [e for e in events if e["event"] == "result_retry"]
            assert retried["error_code"] == "database_unavailable" and retried["attempt_no"] == 1
            finished, = [e for e in events if e["event"] == "job_finished"]
            assert finished["status"] == "succeeded" and finished["error_code"] is None

    asyncio.run(scenario())