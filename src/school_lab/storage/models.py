from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..jobs.models import JobStatus
from ..models import DecisionOutcome

class Base(DeclarativeBase):
    pass

class SubmissionRow(Base):
    __tablename__ = "submissions"

    submission_id: Mapped[str] = mapped_column(Text, primary_key=True)
    student_id: Mapped[str] = mapped_column(Text, index=True)
    assignment_id: Mapped[str] = mapped_column(Text, index=True)
    submission_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)

class AnalysisJobRow(Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        UniqueConstraint("requested_by", "idempotency_key", name="uq_analysis_jobs_request_key"),
        CheckConstraint("attempt_no >= 1", name="ck_analysis_jobs_attempt_no"),
    )

    job_id: Mapped[str] = mapped_column(Text, primary_key=True)
    submission_id: Mapped[str] = mapped_column(
        Text, ForeignKey("submissions.submission_id", ondelete="RESTRICT"), index=True,
    )
    submission_hash: Mapped[str] = mapped_column(String(64))
    analyzer_id: Mapped[str] = mapped_column(Text)
    config_hash: Mapped[str] = mapped_column(String(64))
    context_payload: Mapped[dict[str, object]] = mapped_column(JSONB)
    requested_by: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="ck_analysis_jobs_status", native_enum=False,
             values_callable=lambda values: [value.value for value in values],
             create_constraint=True, validate_strings=True),
    )
    attempt_no: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)

class AnalysisReportRow(Base):
    __tablename__ = "analysis_reports"

    job_id: Mapped[str] = mapped_column(
        Text, ForeignKey("analysis_jobs.job_id", ondelete="RESTRICT"), primary_key=True,
    )
    report_id: Mapped[str] = mapped_column(Text, unique=True)
    analyzer_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)

class AnalysisAttemptRow(Base):
    __tablename__ = "analysis_attempts"
    __table_args__ = (
        CheckConstraint("attempt_no >= 1", name="ck_analysis_attempts_attempt_no"),
        CheckConstraint("status <> 'pending'", name="ck_analysis_attempts_started"),
        CheckConstraint(
            "(status = 'running' AND finished_at IS NULL) OR "
            "(status <> 'running' AND finished_at IS NOT NULL AND finished_at >= started_at)",
            name="ck_analysis_attempts_timestamps",
        ),
    )

    job_id: Mapped[str] = mapped_column(
        Text, ForeignKey("analysis_jobs.job_id", ondelete="RESTRICT"), primary_key=True,
    )
    attempt_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="ck_analysis_attempts_status", native_enum=False,
             values_callable=lambda values: [value.value for value in values],
             create_constraint=True, validate_strings=True),
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)

class TeacherDecisionRow(Base):
    __tablename__ = "teacher_decisions"
    __table_args__ = (
        CheckConstraint("outcome <> 'policy_violation' OR rationale ~ '[^[:space:]]'",
                        name="ck_teacher_decisions_rationale"),
    )

    decision_id: Mapped[str] = mapped_column(Text, primary_key=True)
    report_id: Mapped[str] = mapped_column(
        Text, ForeignKey("analysis_reports.report_id", ondelete="RESTRICT"), index=True,
    )
    teacher_id: Mapped[str] = mapped_column(Text)
    outcome: Mapped[DecisionOutcome] = mapped_column(
        Enum(DecisionOutcome, name="ck_teacher_decisions_outcome", native_enum=False,
             values_callable=lambda values: [value.value for value in values],
             create_constraint=True, validate_strings=True),
    )
    rationale: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))