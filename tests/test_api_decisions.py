import asyncio

import pytest

from api_helpers import api_client, memory_runtime
from school_lab.analyzers import LengthAnalyzer
from school_lab.jobs.models import JobStatus
from school_lab.parser import parse_submission

async def seed(runtime, raw, context):
    value = parse_submission(raw)
    await runtime.submissions.accept(value)
    result = await runtime.service.submit(value.submission_id, "length", context, requested_by="user-1", idempotency_key="key")
    runtime.jobs.store.transition(result.job.job_id, JobStatus.RUNNING)
    report = LengthAnalyzer().analyze(value, context)
    runtime.jobs.store.complete(result.job.job_id, report)
    return report

def test_teacher_creates_history_and_owner_reads_feedback(raw, context) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        report = await seed(runtime, raw, context)
        url = f"/reports/{report.report_id}/decisions"
        async with api_client(runtime) as (client, _):
            assert (await client.get(url, headers=headers["student"])).json() == []
            records = []
            for outcome, rationale in [("needs_clarification", "Уточнить подход"), ("policy_violation", "Обоснование преподавателя")]:
                response = await client.post(url, json={"outcome": outcome, "rationale": rationale}, headers=headers["teacher"])
                assert response.status_code == 201
                records.append(response.json())
                assert response.json()["teacher_id"] == "user-3"
                assert response.json()["report_id"] == report.report_id
            assert records[0]["decision_id"] != records[1]["decision_id"]
            assert (await client.get(url, headers=headers["student"])).json() == records
            assert (await client.get(url, headers=headers["teacher"])).json() == records
            assert runtime.jobs.store.get_report("job-0") == report

    asyncio.run(scenario())

@pytest.mark.parametrize("role", ["student", "other", "other_teacher"])
def test_unauthorized_writer_cannot_discover_or_change_decisions(raw, context, role) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        report = await seed(runtime, raw, context)
        async with api_client(runtime) as (client, _):
            responses = [await client.post(f"/reports/{identifier}/decisions", json={"outcome": "no_issue"},
                                           headers=headers[role]) for identifier in (report.report_id, "missing")]
            assert all(r.status_code == 404 for r in responses)
            assert responses[0].json() == responses[1].json()
            assert await runtime.decisions.for_report(report.report_id) == []
            if role != "student":
                present = await client.get(f"/reports/{report.report_id}/decisions", headers=headers[role])
                missing = await client.get("/reports/missing/decisions", headers=headers[role])
                assert present.status_code == missing.status_code == 404 and present.json() == missing.json()

    asyncio.run(scenario())

@pytest.mark.parametrize("payload", [
    {"outcome": "policy_violation"}, {"outcome": "policy_violation", "rationale": "\t\n "},
    {"outcome": "automatic"}, {"outcome": "no_issue", "teacher_id": "forged"},
    {"outcome": "no_issue", "score": 1}, {"outcome": "no_issue", "report_id": "forged"},
])
def test_decision_validation_rejects_missing_rationale_and_forged_fields(raw, context, payload) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        report = await seed(runtime, raw, context)
        async with api_client(runtime) as (client, _):
            response = await client.post(f"/reports/{report.report_id}/decisions", json=payload, headers=headers["teacher"])
            assert response.status_code == 422
            assert await runtime.decisions.for_report(report.report_id) == []

    asyncio.run(scenario())

def test_decision_routes_require_authentication(raw, context) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        report = await seed(runtime, raw, context)
        async with api_client(runtime) as (client, _):
            url = f"/reports/{report.report_id}/decisions"
            assert (await client.get(url)).status_code == 401
            assert (await client.post(url, json={"outcome": "no_issue"})).status_code == 401

    asyncio.run(scenario())