import asyncio

import pytest

from api_helpers import api_client, auth_configuration
from crash_helpers import run_crash_worker
from job_helpers import ControlledJobAdapter
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.analyzers import LengthAnalyzer
from school_lab.api.routes import ApiRuntime
from school_lab.parser import parse_submission
from school_lab.storage.app import build_persistent_application

@pytest.fixture
def postgres_url() -> str:
    return get_postgres_url()

def test_http_postgres_workflow_and_reports_after_restart(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            auth, headers = auth_configuration()
            for run in range(2):
                async with build_persistent_application(sessions) as application:
                    runtime = ApiRuntime(application.submissions, application.repository, application.service,
                                         auth, {context.assignment.assignment_id: context.assignment})
                    async with api_client(runtime) as (client, _):
                        submitted = await client.post("/submissions", json=raw, headers=headers["student"])
                        assert submitted.status_code == (201 if run == 0 else 200)
                        result = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                                   headers={**headers["student"], "Idempotency-Key": "key"})
                        assert result.status_code == 202 and result.json()["created"] == (run == 0)
                        identifier = result.json()["job_id"]
                        await asyncio.wait_for(application.service.wait(identifier), 10)
                        job = await client.get(f"/jobs/{identifier}", headers=headers["student"])
                        assert job.status_code == 200 and job.json()["status"] == "succeeded"
                        reports = await client.get("/submissions/sub-100/reports", headers=headers["teacher"])
                        assert reports.status_code == 200 and len(reports.json()) == 1
                        if run == 0:
                            saved_identifier, saved_reports = identifier, reports.json()
                        else:
                            assert identifier == saved_identifier and reports.json() == saved_reports
                        for role in ("other", "other_teacher"):
                            assert (await client.get(f"/jobs/{identifier}", headers=headers[role])).status_code == 404
                            assert (await client.get("/submissions/sub-100/reports", headers=headers[role])).status_code == 404
                            assert (await client.post(f"/jobs/{identifier}/cancel", headers=headers[role])).status_code == 404
                        conflict = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "template"},
                                                     headers={**headers["student"], "Idempotency-Key": "key"})
                        assert conflict.status_code == 409

    asyncio.run(scenario())

def test_http_postgres_queue_cancel_and_retry(postgres_url: str, raw: dict, context) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, _):
            auth, headers = auth_configuration()
            adapter = ControlledJobAdapter(LengthAnalyzer().analyze(parse_submission(raw), context), mode="hang")
            async with build_persistent_application(sessions, adapter=adapter, concurrency_limit=1, queue_limit=1) as application:
                runtime = ApiRuntime(application.submissions, application.repository, application.service,
                                     auth, {context.assignment.assignment_id: context.assignment})
                async with api_client(runtime) as (client, _):
                    await client.post("/submissions", json=raw, headers=headers["student"])

                    async def analyze(key):
                        return await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                                 headers={**headers["student"], "Idempotency-Key": key})

                    first = await analyze("first")
                    await asyncio.wait_for(adapter.wait_started(1), 10)
                    second = await analyze("second")
                    assert first.status_code == second.status_code == 202
                    assert (await analyze("overflow")).status_code == 503
                    repeated = await analyze("first")
                    assert repeated.status_code == 202 and not repeated.json()["created"]
                    for response in (second, first):
                        identifier = response.json()["job_id"]
                        cancelled = await client.post(f"/jobs/{identifier}/cancel", headers=headers["student"])
                        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
                    await asyncio.wait_for(application.service.join(), 10)
                    assert adapter.active == 0
                    adapter.mode = "success"
                    adapter.release.set()
                    retry = await analyze("overflow")
                    assert retry.status_code == 202 and retry.json()["created"]
                    await asyncio.wait_for(application.service.wait(retry.json()["job_id"]), 10)
                    reports = await client.get("/submissions/sub-100/reports", headers=headers["student"])
                    assert reports.status_code == 200 and len(reports.json()) == 1

    asyncio.run(scenario())

@pytest.mark.parametrize("point", ["before_save", "after_save"])
def test_http_request_after_process_crash_returns_saved_attempt_without_duplicate(postgres_url, raw, context, tmp_path, point) -> None:
    async def scenario() -> None:
        async with isolated_storage(postgres_url) as (sessions, schema):
            state = await run_crash_worker(schema, raw, context, tmp_path, point)
            auth, headers = auth_configuration()
            async with build_persistent_application(sessions) as application:
                runtime = ApiRuntime(application.submissions, application.repository, application.service,
                                     auth, {context.assignment.assignment_id: context.assignment})
                async with api_client(runtime) as (client, _):
                    url = f"/submissions/{raw['submission_id']}"
                    result = await client.post(url + "/analysis", json={"analyzer_id": "length"},
                                               headers={**headers["student"], "Idempotency-Key": "crash-main"})
                    assert result.status_code == 202
                    assert result.json()["job_id"] == state["job_id"] and not result.json()["created"]
                    assert result.json()["status"] == ("failed" if point == "before_save" else "succeeded")
                    reports = await client.get(url + "/reports", headers=headers["teacher"])
                    assert reports.status_code == 200
                    if point == "before_save":
                        assert result.json()["error"]["code"] == "interrupted" and reports.json() == []
                    else:
                        assert len(reports.json()) == 1 and reports.json()[0]["report_id"] == state["report_id"]
                        again = await client.post(url + "/analysis", json={"analyzer_id": "length"},
                                                  headers={**headers["student"], "Idempotency-Key": "crash-main"})
                        assert again.status_code == 202 and not again.json()["created"]
                        assert (await client.get(url + "/reports", headers=headers["student"])).json() == reports.json()
                    for role in ("other", "other_teacher"):
                        assert (await client.get(url + "/reports", headers=headers[role])).status_code == 404

    asyncio.run(scenario())