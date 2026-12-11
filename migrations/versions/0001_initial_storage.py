from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_storage"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None

def upgrade() -> None:
    op.create_table(
        "submissions",
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("student_id", sa.Text(), nullable=False),
        sa.Column("assignment_id", sa.Text(), nullable=False),
        sa.Column("submission_hash", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("submission_id"),
    )
    op.create_index("ix_submissions_student_id", "submissions", ["student_id"])
    op.create_index("ix_submissions_assignment_id", "submissions", ["assignment_id"])
    op.create_table(
        "analysis_jobs",
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("submission_hash", sa.String(64), nullable=False),
        sa.Column("analyzer_id", sa.Text(), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("context_payload", postgresql.JSONB(), nullable=False),
        sa.Column("requested_by", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Enum(
            "pending", "running", "succeeded", "failed", "cancelled", "timed_out",
            name="ck_analysis_jobs_status", native_enum=False, create_constraint=True,
        ), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("job_id"),
        sa.ForeignKeyConstraint(["submission_id"], ["submissions.submission_id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("requested_by", "idempotency_key", name="uq_analysis_jobs_request_key"),
        sa.CheckConstraint("attempt_no >= 1", name="ck_analysis_jobs_attempt_no"),
    )
    op.create_index("ix_analysis_jobs_submission_id", "analysis_jobs", ["submission_id"])
    op.create_table(
        "analysis_reports",
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("report_id", sa.Text(), nullable=False),
        sa.Column("analyzer_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("job_id"),
        sa.ForeignKeyConstraint(["job_id"], ["analysis_jobs.job_id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("report_id"),
    )

def downgrade() -> None:
    op.drop_table("analysis_reports")
    op.drop_index("ix_analysis_jobs_submission_id", table_name="analysis_jobs")
    op.drop_table("analysis_jobs")
    op.drop_index("ix_submissions_assignment_id", table_name="submissions")
    op.drop_index("ix_submissions_student_id", table_name="submissions")
    op.drop_table("submissions")