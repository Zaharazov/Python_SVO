import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("RUN_COMPOSE_TESTS") != "1",
                                reason="Для проверки Docker Compose нужен RUN_COMPOSE_TESTS=1")

def wait_ready(client):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if client.get("/health/ready").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    pytest.fail("API did not become ready")

def test_compose_migrations_decisions_restart_and_database_outage(tmp_path, raw):
    environment = os.environ.copy()
    environment.update({name: secrets.token_urlsafe(24)
                        for name in ("POSTGRES_PASSWORD", "STUDENT_TOKEN", "TEACHER_TOKEN")})
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment["API_PORT"] = str(port)
    env_file = tmp_path / "empty.env"
    env_file.write_text("", encoding="utf-8")
    command = ["docker", "compose", "--project-name", "school-lab-test-" + uuid4().hex[:12],
               "--file", str(ROOT / "compose.yaml"), "--env-file", str(env_file)]

    def compose(*args):
        result = subprocess.run(command + list(args), cwd=ROOT, env=environment,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        if result.returncode:
            message = result.stdout + result.stderr
            for name in ("POSTGRES_PASSWORD", "STUDENT_TOKEN", "TEACHER_TOKEN"):
                message = message.replace(environment[name], "[redacted]")
            pytest.fail(message)
        return result.stdout

    student = {"Authorization": "Bearer " + environment["STUDENT_TOKEN"]}
    teacher = {"Authorization": "Bearer " + environment["TEACHER_TOKEN"]}
    raw.update(student_id="student-001", code="# private-source-" + uuid4().hex + "\nprint(1)\n")
    try:
        compose("up", "--build", "--detach", "--wait", "--wait-timeout", "180")
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
            assert client.get("/health/live").status_code == 200
            assert client.get("/health/ready").status_code == 200
            assert client.post("/submissions", json=raw).status_code == 401
            assert client.post("/submissions", json=raw, headers=student).status_code == 201
            request_headers = {**student, "Idempotency-Key": "compose-analysis"}
            response = client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=request_headers)
            assert response.status_code == 202
            job_id = response.json()["job_id"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                job = client.get(f"/jobs/{job_id}", headers=student)
                assert job.status_code == 200
                if job.json()["status"] == "succeeded":
                    break
                time.sleep(0.1)
            else:
                pytest.fail("Analysis did not succeed")
            repeated = client.post("/submissions/sub-100/analysis", json={"analyzer_id": "length"}, headers=request_headers)
            assert repeated.json()["job_id"] == job_id
            reports = client.get("/submissions/sub-100/reports", headers=teacher)
            assert reports.status_code == 200
            report, = reports.json()
            path = f"/reports/{report['report_id']}/decisions"
            assert client.get(path, headers=student).json() == []
            assert client.post(path, json={"outcome": "no_issue"}, headers=student).status_code == 404
            decisions = []
            for payload in ({"outcome": "needs_clarification"},
                            {"outcome": "policy_violation", "rationale": "Teacher reviewed the evidence"}):
                response = client.post(path, json=payload, headers=teacher)
                assert response.status_code == 201
                decisions.append(response.json())
            compose("restart", "api")
            wait_ready(client)
            assert client.get(path, headers=student).json() == decisions
            assert client.get("/submissions/sub-100/reports", headers=student).json() == [report]
            compose("stop", "db")
            assert client.get("/health/live").status_code == 200
            assert client.get("/health/ready").status_code == 503
            compose("start", "db")
            wait_ready(client)
            assert client.get(path, headers=student).json() == decisions
        logs = compose("logs", "--no-color", "api")
        for value in (environment["POSTGRES_PASSWORD"], environment["STUDENT_TOKEN"],
                      environment["TEACHER_TOKEN"], raw["code"].splitlines()[0]):
            assert value not in logs
    finally:
        compose("down", "--volumes", "--remove-orphans", "--rmi", "local")