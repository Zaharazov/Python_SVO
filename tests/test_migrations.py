from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Enum, UniqueConstraint
from sqlalchemy.dialects.postgresql import dialect

from school_lab.storage.models import Base

ROOT = Path(__file__).parent.parent

def test_decision_revision_is_the_only_head_and_follows_attempts() -> None:
    scripts = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    assert scripts.get_heads() == ["0003_teacher_decisions"]
    assert scripts.get_revision("0003_teacher_decisions").down_revision == "0002_analysis_attempts"
    assert scripts.get_revision("0002_analysis_attempts").down_revision == "0001_initial_storage"
    assert scripts.get_revision("0001_initial_storage").down_revision is None

def test_upgrade_generates_postgresql_sql_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    output = StringIO()
    command.upgrade(Config(str(ROOT / "alembic.ini"), output_buffer=output), "head", sql=True)
    sql = output.getvalue()
    assert "BEGIN;" in sql and "COMMIT;" in sql
    assert sql.index("CREATE TABLE submissions") < sql.index("CREATE TABLE analysis_jobs")
    assert sql.index("CREATE TABLE analysis_jobs") < sql.index("CREATE TABLE analysis_reports")
    assert sql.index("CREATE TABLE analysis_reports") < sql.index("CREATE TABLE teacher_decisions")
    assert sql.index("CREATE TABLE analysis_jobs") < sql.index("CREATE TABLE analysis_attempts")
    assert "0001_initial_storage" in sql
    assert "JSONB" in sql and "TIMESTAMP WITH TIME ZONE" in sql
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            assert f"CREATE INDEX {index.name} ON {table.name}" in sql

def test_downgrade_removes_dependents_before_submissions() -> None:
    output = StringIO()
    command.downgrade(Config(str(ROOT / "alembic.ini"), output_buffer=output), "head:base", sql=True)
    sql = output.getvalue()
    assert sql.index("DROP TABLE analysis_attempts") < sql.index("DROP TABLE analysis_jobs")
    assert sql.index("DROP TABLE analysis_reports") < sql.index("DROP TABLE analysis_jobs")
    assert sql.index("DROP TABLE teacher_decisions") < sql.index("DROP TABLE analysis_reports")
    assert sql.index("DROP TABLE analysis_jobs") < sql.index("DROP TABLE submissions")

def test_migration_tables_match_orm_columns_keys_and_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    tables = {}
    original = Operations.create_table

    def capture(self, *args, **kwargs):
        table = original(self, *args, **kwargs)
        tables[table.name] = table
        return table

    monkeypatch.setattr(Operations, "create_table", capture)
    command.upgrade(Config(str(ROOT / "alembic.ini"), output_buffer=StringIO()), "head", sql=True)
    assert set(tables) == set(Base.metadata.tables)
    for name, actual in tables.items():
        expected = Base.metadata.tables[name]
        assert [(c.name, c.nullable, str(c.type.compile(dialect=dialect()))) for c in actual.columns] == [
            (c.name, c.nullable, str(c.type.compile(dialect=dialect()))) for c in expected.columns
        ]
        assert list(actual.primary_key.columns.keys()) == list(expected.primary_key.columns.keys())
        for column in expected.columns:
            if isinstance(column.type, Enum):
                assert actual.c[column.name].type.enums == column.type.enums
        assert {(f.parent.name, f.target_fullname, f.ondelete) for f in actual.foreign_keys} == {
            (f.parent.name, f.target_fullname, f.ondelete) for f in expected.foreign_keys
        }
        assert {tuple(c.columns.keys()) for c in actual.constraints if isinstance(c, UniqueConstraint)} == {
            tuple(c.columns.keys()) for c in expected.constraints if isinstance(c, UniqueConstraint)
        }
        assert {c.name for c in actual.constraints if isinstance(c, CheckConstraint)} == {
            c.name for c in expected.constraints if isinstance(c, CheckConstraint)
        }

def test_online_migration_requires_database_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")