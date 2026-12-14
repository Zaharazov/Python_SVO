import os
import traceback

import pytest
from sqlalchemy import make_url

from school_lab.api import entrypoint
from school_lab.api.auth import TokenAuthAdapter

@pytest.fixture
def container_environment(monkeypatch):
    values = {"POSTGRES_PASSWORD": "password@:/?#%", "STUDENT_TOKEN": "student-test-token",
              "TEACHER_TOKEN": "teacher-test-token", "POSTGRES_HOST": "db",
              "POSTGRES_USER": "school_lab", "POSTGRES_DB": "school_lab"}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("DATABASE_URL", "must-be-replaced")
    monkeypatch.setenv("AUTH_CONFIG", "must-be-replaced")
    return values

def test_container_configuration_encodes_password_and_separates_roles(tmp_path, container_environment):
    path = tmp_path / "auth.json"
    entrypoint.configure_runtime(path)
    url = make_url(os.environ["DATABASE_URL"])
    assert url.password == container_environment["POSTGRES_PASSWORD"]
    assert (url.drivername, url.host, url.database) == ("postgresql+asyncpg", "db", "school_lab")
    auth = TokenAuthAdapter.from_file(path)
    student = auth.authenticate("Bearer " + container_environment["STUDENT_TOKEN"])
    teacher = auth.authenticate("Bearer " + container_environment["TEACHER_TOKEN"])
    assert student.role == "student" and student.student_id == "student-001"
    assert teacher.role == "teacher" and teacher.assignment_ids == ("assignment-01",)
    assert os.environ["AUTH_CONFIG"] == str(path)

@pytest.mark.parametrize("name", ["POSTGRES_PASSWORD", "STUDENT_TOKEN", "TEACHER_TOKEN"])
def test_container_rejects_missing_secrets(tmp_path, container_environment, monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(ValueError, match=name):
        entrypoint.configure_runtime(tmp_path / "auth.json")

def test_container_rejects_same_token_for_both_roles(tmp_path, container_environment, monkeypatch):
    monkeypatch.setenv("TEACHER_TOKEN", container_environment["STUDENT_TOKEN"])
    with pytest.raises(ValueError):
        entrypoint.configure_runtime(tmp_path / "auth.json")

def test_container_migrates_before_starting_single_worker(container_environment, monkeypatch):
    actions = []

    def upgrade(config, revision):
        assert os.path.isfile(os.environ["AUTH_CONFIG"])
        assert config.get_main_option("script_location").endswith("migrations")
        actions.append(revision)

    def execute(file, args):
        assert actions == ["head"]
        assert file == "python"
        assert args == ["python", "-m", "uvicorn", "school_lab.api.app:create_app", "--factory",
                        "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
        actions.append("api")

    monkeypatch.setattr(entrypoint.command, "upgrade", upgrade)
    monkeypatch.setattr(entrypoint.os, "execvp", execute)
    entrypoint.main()
    assert actions == ["head", "api"]
    assert not os.path.exists(os.environ["AUTH_CONFIG"])

def test_container_does_not_start_api_or_leak_secrets_when_migration_fails(container_environment, monkeypatch):
    def fail(config, revision):
        raise RuntimeError(" ".join(container_environment.values()))

    def unexpected_start(*args):
        pytest.fail("API must not start after a failed migration")

    monkeypatch.setattr(entrypoint.command, "upgrade", fail)
    monkeypatch.setattr(entrypoint.os, "execvp", unexpected_start)
    with pytest.raises(SystemExit) as caught:
        entrypoint.main()
    rendered = "".join(traceback.format_exception(caught.value))
    for key in ("POSTGRES_PASSWORD", "STUDENT_TOKEN", "TEACHER_TOKEN"):
        assert container_environment[key] not in rendered
    assert not os.path.exists(os.environ["AUTH_CONFIG"])