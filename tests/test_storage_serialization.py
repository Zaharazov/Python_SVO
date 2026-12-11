import asyncio
import json
from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from school_lab.analyzers import LengthAnalyzer
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.parser import parse_submission
from school_lab.storage.repositories import PostgresJobRepository
from school_lab.storage.serialization import (
    context_from_row, job_from_row, job_to_row, report_from_row, report_to_row,
    submission_from_row, submission_to_row,
)

def test_submission_round_trip_preserves_original_and_rejects_changed_hash(raw: dict) -> None:
    raw["code"] = "\nprint(1)  \n\n"
    original = parse_submission(raw)
    row = submission_to_row(original)
    row.payload = json.loads(json.dumps(row.payload))
    assert submission_from_row(row) == original
    row.payload["code"] = "changed"
    with pytest.raises(ValueError):
        submission_from_row(row)

def test_job_and_context_round_trip(raw: dict, context) -> None:
    value = parse_submission(raw)
    job = AnalysisJob("job-1", value.submission_id, submission_hash(value), "length", stable_hash(context.config_payload()))
    row = job_to_row(job, context, requested_by="student-100", idempotency_key="request-1")
    row.context_payload = json.loads(json.dumps(row.context_payload))
    assert job_from_row(row) == job
    assert context_from_row(row) == context
    row.context_payload["config_version"] = "2"
    with pytest.raises(ValueError):
        context_from_row(row)

def test_job_serialization_rejects_wrong_config_and_empty_key(raw: dict, context) -> None:
    value = parse_submission(raw)
    job = AnalysisJob("job-1", value.submission_id, submission_hash(value), "length", stable_hash(context.config_payload()))
    with pytest.raises(ValueError):
        job_to_row(replace(job, config_hash="wrong"), context, requested_by="student", idempotency_key="key")
    with pytest.raises(ValueError):
        job_to_row(job, context, requested_by="student", idempotency_key=" ")

def test_report_round_trip_restores_immutable_evidence_and_checks_metadata(raw: dict, context) -> None:
    report = LengthAnalyzer().analyze(parse_submission(raw), context)
    row = report_to_row("job-1", report)
    row.payload = json.loads(json.dumps(row.payload))
    restored = report_from_row(row)
    assert restored == report
    assert isinstance(restored.findings, tuple) and isinstance(restored.findings[0].evidence, tuple)
    row.report_id = "other"
    with pytest.raises(ValueError):
        report_from_row(row)

def test_report_deserialization_rejects_wrong_field_types(raw: dict, context) -> None:
    row = report_to_row("job-1", LengthAnalyzer().analyze(parse_submission(raw), context))
    row.payload["review_required"] = "yes"
    with pytest.raises(ValueError):
        report_from_row(row)

def test_postgres_success_requires_complete_before_any_database_access() -> None:
    async def scenario() -> None:
        repository = PostgresJobRepository(async_sessionmaker())
        with pytest.raises(ValueError, match="complete"):
            await repository.transition("job", JobStatus.SUCCEEDED)

    asyncio.run(scenario())