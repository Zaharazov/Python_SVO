import json
from dataclasses import asdict

from sqlalchemy import Enum, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, dialect
from sqlalchemy.schema import CreateTable

from school_lab.analyzers import LengthAnalyzer
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.models import JobStatus
from school_lab.parser import parse_submission
from school_lab.storage.models import AnalysisJobRow, AnalysisReportRow, Base, SubmissionRow

def test_submission_json_round_trip_preserves_source_time_and_hash(raw: dict) -> None:
    raw["code"] = "\n# original\n  \nprint(1)\n\n"
    value = parse_submission(raw)
    row = SubmissionRow(
        submission_id=value.submission_id, student_id=value.student_id,
        assignment_id=value.assignment_id, submission_hash=submission_hash(value), payload=asdict(value),
    )
    payload = json.loads(json.dumps(row.payload))
    restored = parse_submission(payload)
    assert restored == value
    assert restored.code == raw["code"] and restored.submitted_at == raw["submitted_at"]
    assert submission_hash(restored) == row.submission_hash

def test_postgresql_schema_compiles_with_payloads_and_version_links() -> None:
    assert set(Base.metadata.tables) == {"submissions", "analysis_jobs", "analysis_reports", "analysis_attempts", "teacher_decisions"}
    for table in Base.metadata.sorted_tables:
        sql = str(CreateTable(table).compile(dialect=dialect()))
        assert "CREATE TABLE" in sql
    assert isinstance(SubmissionRow.__table__.c.payload.type, JSONB)
    assert isinstance(AnalysisJobRow.__table__.c.context_payload.type, JSONB)
    assert isinstance(AnalysisReportRow.__table__.c.payload.type, JSONB)
    job_fk, = AnalysisJobRow.__table__.c.submission_id.foreign_keys
    report_fk, = AnalysisReportRow.__table__.c.job_id.foreign_keys
    assert job_fk.target_fullname == "submissions.submission_id"
    assert report_fk.target_fullname == "analysis_jobs.job_id"
    assert job_fk.ondelete == report_fk.ondelete == "RESTRICT"
    assert list(AnalysisReportRow.__table__.primary_key.columns.keys()) == ["job_id"]

def test_idempotency_key_is_scoped_to_requesting_principal() -> None:
    constraints = [c for c in AnalysisJobRow.__table__.constraints if isinstance(c, UniqueConstraint)]
    assert any(list(c.columns.keys()) == ["requested_by", "idempotency_key"] for c in constraints)

def test_job_status_values_match_domain_and_timestamps_have_timezones() -> None:
    table = AnalysisJobRow.__table__
    status_type = table.c.status.type
    assert isinstance(status_type, Enum)
    assert set(status_type.enums) == {status.value for status in JobStatus}
    for name in ("created_at", "started_at", "finished_at"):
        assert table.c[name].type.timezone
    assert not table.c.created_at.nullable
    assert table.c.started_at.nullable and table.c.finished_at.nullable

def test_jsonb_serializes_report_evidence_and_configuration(raw: dict, context) -> None:
    report = LengthAnalyzer().analyze(parse_submission(raw), context)
    processor = AnalysisReportRow.__table__.c.payload.type.bind_processor(dialect())
    assert processor is not None
    payload = json.loads(processor(asdict(report)))
    assert payload["analyzer_version"] == report.analyzer_version
    assert payload["findings"][0]["evidence"][0]["start_line"] >= 1
    config = json.loads(processor(context.config_payload()))
    assert stable_hash(config) == report.config_hash