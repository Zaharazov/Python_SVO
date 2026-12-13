import asyncio

import pytest

from crash_helpers import run_crash_worker
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.jobs.models import JobStatus
from school_lab.parser import parse_submission
from school_lab.storage.app import build_persistent_application
from school_lab.storage.repositories import PostgresJobRepository

@pytest.fixture
def postgres_url():
    return get_postgres_url()

@pytest.mark.parametrize("point", ["before_save", "after_save"])
def test_process_crash_preserves_history_and_canonical_result(postgres_url, raw, context, tmp_path, point) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, schema):
            state = await run_crash_worker(schema, raw, context, tmp_path, point)
            identifier = state["job_id"]
            repository = PostgresJobRepository(sessions)
            history = await repository.attempts(identifier)
            assert [a.attempt_no for a in history] == [1, 2]
            assert history[0].status == JobStatus.FAILED
            assert history[0].error_code == "dependency_unavailable"
            assert (await repository.get(state["pending_id"])).status == JobStatus.PENDING
            assert await repository.attempts(state["pending_id"]) == []
            if point == "before_save":
                assert (await repository.get(identifier)).status == JobStatus.RUNNING
                assert history[1].status == JobStatus.RUNNING
                assert await repository.get_report(identifier) is None
            else:
                assert (await repository.get(identifier)).status == JobStatus.SUCCEEDED
                assert history[1].status == JobStatus.SUCCEEDED
                assert (await repository.get_report(identifier)).report_id == state["report_id"]

            async with build_persistent_application(sessions) as app:
                value = parse_submission(raw)
                assert await app.submissions.get(value.submission_id) == value
                assert (await app.service.get(state["pending_id"])).status == JobStatus.CANCELLED
                assert (await app.service.get_error(state["pending_id"])).code == "interrupted"
                assert await app.repository.attempts(state["pending_id"]) == []
                repeated = await app.service.submit(value.submission_id, "length", context,
                                                    requested_by="user-1", idempotency_key="crash-main")
                assert not repeated.created and repeated.job.job_id == identifier
                recovered_history = await app.repository.attempts(identifier)
                assert recovered_history[0] == history[0]
                if point == "before_save":
                    assert repeated.job.status == JobStatus.FAILED
                    assert recovered_history[1].status == JobStatus.FAILED
                    assert recovered_history[1].error_code == "interrupted"
                    assert await app.service.get_report(identifier) is None
                    retry = await app.service.submit(value.submission_id, "length", context,
                                                    requested_by="user-1", idempotency_key="after-crash")
                    assert retry.created and retry.job.job_id != identifier
                    assert (await asyncio.wait_for(app.service.wait(retry.job.job_id), 10)).status == JobStatus.SUCCEEDED
                    assert await app.repository.attempts(identifier) == recovered_history
                else:
                    assert repeated.job.status == JobStatus.SUCCEEDED
                    assert recovered_history == history
                    report = await app.service.get_report(identifier)
                    for _ in range(2):
                        assert await app.repository.complete(identifier, report) == repeated.job
                        assert await app.repository.complete_if_running(identifier, report) == repeated.job
                    assert await app.repository.attempts(identifier) == history
                assert len(await app.repository.reports_for_submission(value.submission_id)) == 1

            async with build_persistent_application(sessions) as reopened:
                assert await reopened.repository.attempts(identifier) == recovered_history
                assert len(await reopened.repository.reports_for_submission(raw["submission_id"])) == 1

    asyncio.run(scenario())