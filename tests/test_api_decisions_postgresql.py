import asyncio

from api_helpers import api_client, auth_configuration
from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.api.routes import ApiRuntime
from school_lab.storage.app import build_persistent_application
from school_lab.storage.repositories import PostgresDecisionRepository

def test_submission_analysis_teacher_decisions_and_student_feedback_survive_restart(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            auth, headers = auth_configuration()
            records = []
            for run in range(2):
                async with build_persistent_application(sessions) as app:
                    runtime = ApiRuntime(app.submissions, app.repository, app.service, auth,
                                         {context.assignment.assignment_id: context.assignment},
                                         decisions=PostgresDecisionRepository(sessions))
                    async with api_client(runtime) as (client, _):
                        if run == 0:
                            assert (await client.post("/submissions", json=raw, headers=headers["student"])).status_code == 201
                            request = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                                        headers={**headers["student"], "Idempotency-Key": "key"})
                            assert request.status_code == 202
                            await asyncio.wait_for(app.service.wait(request.json()["job_id"]), 10)
                            reports = await client.get("/submissions/sub-100/reports", headers=headers["teacher"])
                            report = reports.json()[0]
                            path = f"/reports/{report['report_id']}/decisions"
                            assert (await client.get(path, headers=headers["student"])).json() == []
                            for payload in [{"outcome": "no_issue"}, {"outcome": "policy_violation", "rationale": "Обоснование преподавателя"}]:
                                response = await client.post(path, json=payload, headers=headers["teacher"])
                                assert response.status_code == 201
                                records.append(response.json())
                                assert records[-1]["teacher_id"] == "user-3"
                        assert (await client.get(path, headers=headers["student"])).json() == records
                        assert (await client.get("/submissions/sub-100/reports", headers=headers["student"])).json() == [report]
                        for role in ("student", "other", "other_teacher"):
                            response = await client.post(path, json={"outcome": "no_issue"}, headers=headers[role])
                            assert response.status_code == 404
                        for role in ("other", "other_teacher"):
                            assert (await client.get(path, headers=headers[role])).status_code == 404
                        assert len(await runtime.decisions.for_report(report["report_id"])) == 2

    asyncio.run(scenario())