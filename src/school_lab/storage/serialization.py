from dataclasses import asdict
from datetime import datetime

from pydantic import TypeAdapter

from ..hashing import canonical_json, stable_hash, submission_hash
from ..jobs.models import AnalysisJob
from ..models import AnalysisContext, AnalysisReport, Submission
from ..parser import parse_submission
from .models import AnalysisJobRow, AnalysisReportRow, SubmissionRow

def submission_to_row(value: Submission) -> SubmissionRow:
    return SubmissionRow(
        submission_id=value.submission_id, student_id=value.student_id,
        assignment_id=value.assignment_id, submission_hash=submission_hash(value), payload=asdict(value),
    )

def submission_from_row(row: SubmissionRow) -> Submission:
    value = parse_submission(row.payload)
    if (value.submission_id, value.student_id, value.assignment_id, submission_hash(value)) != (
        row.submission_id, row.student_id, row.assignment_id, row.submission_hash,
    ):
        raise ValueError("Сохранённая сдача не соответствует метаданным")
    return value

def context_from_row(row: AnalysisJobRow) -> AnalysisContext:
    context = TypeAdapter(AnalysisContext).validate_json(canonical_json(row.context_payload), strict=True)
    if stable_hash(context.config_payload()) != row.config_hash:
        raise ValueError("Сохранённая конфигурация не соответствует хешу")
    return context

def job_to_row(
    value: AnalysisJob, context: AnalysisContext, *, requested_by: str, idempotency_key: str,
) -> AnalysisJobRow:
    if not requested_by.strip() or not idempotency_key.strip():
        raise ValueError("Пользователь и ключ идемпотентности обязательны")
    if value.config_hash != stable_hash(context.config_payload()):
        raise ValueError("Конфигурация не соответствует хешу задания")
    return AnalysisJobRow(
        **asdict(value), context_payload=context.config_payload(),
        requested_by=requested_by, idempotency_key=idempotency_key,
    )

def job_from_row(row: AnalysisJobRow) -> AnalysisJob:
    return AnalysisJob(
        job_id=row.job_id, submission_id=row.submission_id, submission_hash=row.submission_hash,
        analyzer_id=row.analyzer_id, config_hash=row.config_hash, status=row.status, attempt_no=row.attempt_no,
        created_at=row.created_at, started_at=row.started_at, finished_at=row.finished_at,
    )

def report_to_row(job_id: str, report: AnalysisReport) -> AnalysisReportRow:
    return AnalysisReportRow(
        job_id=job_id, report_id=report.report_id, analyzer_version=report.analyzer_version,
        created_at=datetime.fromisoformat(report.created_at), payload=asdict(report),
    )

def report_from_row(row: AnalysisReportRow) -> AnalysisReport:
    report = TypeAdapter(AnalysisReport).validate_json(canonical_json(row.payload), strict=True)
    if (report.report_id, report.analyzer_version, datetime.fromisoformat(report.created_at)) != (
        row.report_id, row.analyzer_version, row.created_at,
    ):
        raise ValueError("Сохранённый отчёт не соответствует метаданным")
    return report