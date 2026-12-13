import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from api_helpers import api_client, memory_runtime
from school_lab.api import app as app_module
from school_lab.analyzers import LengthAnalyzer
from school_lab.jobs.executor import QueueFullError
from school_lab.jobs.models import JobStatus
from school_lab.parser import parse_submission

def test_http_submission_analysis_report_and_cancellation(raw: dict, context) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        async with api_client(runtime) as (client, app):
            created = await client.post("/submissions", json=raw, headers=headers["student"])
            assert created.status_code == 201 and created.json()["status"] == "accepted"
            assert (await client.post("/submissions", json=raw, headers=headers["student"])).status_code == 200
            auth = {**headers["student"], "Idempotency-Key": "key"}
            result = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=auth)
            assert result.status_code == 202 and result.json()["created"]
            identifier = result.json()["job_id"]
            repeated = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=auth)
            assert repeated.status_code == 202 and not repeated.json()["created"]
            assert repeated.json()["job_id"] == identifier
            assert (await client.get(f"/jobs/{identifier}", headers=headers["student"])).json()["status"] == "pending"
            runtime.jobs.store.transition(identifier, JobStatus.RUNNING)
            report = LengthAnalyzer().analyze(parse_submission(raw), context)
            runtime.jobs.store.complete(identifier, report)
            for role in ("student", "teacher"):
                response = await client.get("/submissions/sub-100/reports", headers=headers[role])
                assert response.status_code == 200 and response.json()[0]["report_id"] == report.report_id
            response = await client.post(f"/jobs/{identifier}/cancel", headers=headers["student"])
            assert response.status_code == 200 and response.json()["status"] == "succeeded"
        assert not hasattr(app.state, "runtime")

    asyncio.run(scenario())

@pytest.mark.parametrize("role", ["other", "other_teacher"])
def test_http_foreign_and_missing_objects_are_indistinguishable(raw: dict, context, role: str) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        async with api_client(runtime) as (client, _):
            await client.post("/submissions", json=raw, headers=headers["student"])
            result = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                       headers={**headers["student"], "Idempotency-Key": "key"})
            identifier = result.json()["job_id"]
            for method, existing, missing, body in [
                ("GET", f"/jobs/{identifier}", "/jobs/missing", None),
                ("GET", "/submissions/sub-100/reports", "/submissions/missing/reports", None),
                ("POST", f"/jobs/{identifier}/cancel", "/jobs/missing/cancel", None),
                ("POST", "/submissions/sub-100/analysis", "/submissions/missing/analysis", {"analyzer_id": "length"}),
            ]:
                auth = {**headers[role], "Idempotency-Key": "probe"}
                a = await client.request(method, existing, json=body, headers=auth)
                b = await client.request(method, missing, json=body, headers=auth)
                assert a.status_code == b.status_code == 404
                assert a.json() == b.json() == {"detail": "Объект не найден"}
            forged = {**raw, "student_id": "student-200" if role == "other" else raw["student_id"],
                      "assignment_id": "other" if role == "other_teacher" else raw["assignment_id"]}
            assert (await client.post("/submissions", json=forged, headers=headers[role])).status_code == 404

    asyncio.run(scenario())

def test_http_conflicts_and_validation(raw: dict, context) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)
        async with api_client(runtime) as (client, _):
            await client.post("/submissions", json=raw, headers=headers["student"])
            assert (await client.post("/submissions", json={**raw, "code": "print(2)"}, headers=headers["student"])).status_code == 409
            auth = {**headers["student"], "Idempotency-Key": "key"}
            await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=auth)
            conflict = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length", "config_version": "2"}, headers=auth)
            assert conflict.status_code == 409 and conflict.json()["field"] == "idempotency_key"
            for payload in ({"analyzer_id": "missing"}, {"analyzer_id": ""}, {"analyzer_id": "length", "role": "teacher"}):
                assert (await client.post("/submissions/sub-100/analysis", json=payload, headers=auth)).status_code == 422
            assert (await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=headers["student"])).status_code == 422
            assert (await client.post("/submissions", json={**raw, "schema_version": True}, headers=headers["student"])).status_code == 422

    asyncio.run(scenario())

@pytest.mark.parametrize("authorization", [None, "Bearer unknown", "Basic unknown"])
def test_http_routes_require_valid_authentication(raw: dict, context, authorization: str | None) -> None:
    async def scenario() -> None:
        runtime, _ = memory_runtime(context)
        async with api_client(runtime) as (client, _):
            headers = {} if authorization is None else {"Authorization": authorization}
            for method, path, body in [
                ("POST", "/submissions", raw), ("POST", "/submissions/sub-100/analysis", {"analyzer_id": "length"}),
                ("GET", "/jobs/missing", None), ("GET", "/submissions/sub-100/reports", None),
                ("POST", "/jobs/missing/cancel", None),
            ]:
                response = await client.request(method, path, json=body, headers=headers)
                assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"

    asyncio.run(scenario())

def test_http_queue_rejection_is_explicit(raw: dict, context, monkeypatch) -> None:
    async def scenario() -> None:
        runtime, headers = memory_runtime(context)

        async def full(*args, **kwargs):
            raise QueueFullError("full")

        async with api_client(runtime) as (client, _):
            await client.post("/submissions", json=raw, headers=headers["student"])
            monkeypatch.setattr(runtime.service, "submit", full)
            response = await client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"},
                                         headers={**headers["student"], "Idempotency-Key": "key"})
            assert response.status_code == 503
            assert await runtime.submissions.get("sub-100") == parse_submission(raw)

    asyncio.run(scenario())

def test_configured_lifespan_loads_local_auth_and_closes_resources(context, tmp_path, monkeypatch) -> None:
    runtime, headers = memory_runtime(context)
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"credentials": [
        {"token": value["Authorization"].removeprefix("Bearer "),
         "principal": runtime.auth.authenticate(value["Authorization"]).model_dump(mode="json")}
        for value in headers.values()
    ]}), encoding="utf-8")
    assignment_file = tmp_path / "assignment.json"
    assignment_file.write_text(json.dumps(asdict(context.assignment)), encoding="utf-8")
    monkeypatch.setenv("AUTH_CONFIG", str(auth_file))
    monkeypatch.setenv("ASSIGNMENTS_PATH", str(assignment_file))
    events = []
    sessions = object()

    @asynccontextmanager
    async def database():
        events.append("database_open")
        try:
            yield SimpleNamespace(sessions=sessions)
        finally:
            events.append("database_closed")

    @asynccontextmanager
    async def application(value):
        assert value is sessions
        events.append("executor_open")
        try:
            yield SimpleNamespace(submissions=runtime.submissions, repository=runtime.jobs, service=runtime.service)
        finally:
            events.append("executor_closed")

    monkeypatch.setattr(app_module, "open_database", database)
    monkeypatch.setattr(app_module, "build_persistent_application", application)

    async def scenario() -> None:
        app = app_module.create_app()
        assert events == []
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/jobs/missing", headers=headers["student"])
                assert response.status_code == 404
            assert events == ["database_open", "executor_open"]
        assert events == ["database_open", "executor_open", "executor_closed", "database_closed"]
        assert not hasattr(app.state, "runtime")

    asyncio.run(scenario())

def test_startup_requires_explicit_auth_configuration(monkeypatch) -> None:
    monkeypatch.delenv("AUTH_CONFIG", raising=False)

    async def scenario() -> None:
        app = app_module.create_app()
        with pytest.raises(ValueError, match="AUTH_CONFIG"):
            async with app.router.lifespan_context(app):
                pass

    asyncio.run(scenario())