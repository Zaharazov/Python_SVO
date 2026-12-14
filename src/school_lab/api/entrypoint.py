import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from alembic.config import Config
from sqlalchemy import URL

from .auth import TokenAuthAdapter

def configure_runtime(auth_path: Path) -> None:
    required = ("POSTGRES_PASSWORD", "STUDENT_TOKEN", "TEACHER_TOKEN")
    for name in required:
        if not os.environ.get(name):
            raise ValueError(f"Не задан {name}")
    student_token, teacher_token = os.environ["STUDENT_TOKEN"], os.environ["TEACHER_TOKEN"]
    if student_token == teacher_token:
        raise ValueError("Токены студента и преподавателя должны различаться")
    auth_path.write_text(json.dumps({"credentials": [
        {"token": student_token, "principal": {
            "principal_id": "local-student-001", "role": "student", "student_id": "student-001"}},
        {"token": teacher_token, "principal": {
            "principal_id": "local-teacher", "role": "teacher", "assignment_ids": ["assignment-01"]}},
    ]}), encoding="utf-8")
    auth_path.chmod(0o600)
    TokenAuthAdapter.from_file(auth_path)
    os.environ["AUTH_CONFIG"] = str(auth_path)
    os.environ["DATABASE_URL"] = URL.create(
        "postgresql+asyncpg", username=os.environ.get("POSTGRES_USER", "school_lab"),
        password=os.environ["POSTGRES_PASSWORD"], host=os.environ.get("POSTGRES_HOST", "db"),
        port=5432, database=os.environ.get("POSTGRES_DB", "school_lab"),
    ).render_as_string(hide_password=False)

def main() -> None:
    with TemporaryDirectory(prefix="school-lab-auth-") as directory:
        try:
            configure_runtime(Path(directory) / "auth.json")
            command.upgrade(Config("alembic.ini"), "head")
        except Exception:
            raise SystemExit("Не удалось настроить приложение или применить миграции; проверьте окружение и доступность БД") from None
        os.execvp("python", [
            "python", "-m", "uvicorn", "school_lab.api.app:create_app", "--factory",
            "--host", "0.0.0.0", "--port", "8000", "--workers", "1",
        ])

if __name__ == "__main__":
    main()