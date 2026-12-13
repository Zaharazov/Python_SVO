from alembic import op
import sqlalchemy as sa

revision: str = "0002_analysis_attempts"
down_revision: str | None = "0001_initial_storage"
branch_labels: str | None = None
depends_on: str | None = None

def upgrade() -> None:
    op.create_table(
        "analysis_attempts",
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.Enum(
            "pending", "running", "succeeded", "failed", "cancelled", "timed_out",
            name="ck_analysis_attempts_status", native_enum=False, create_constraint=True,
        ), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("job_id", "attempt_no"),
        sa.ForeignKeyConstraint(["job_id"], ["analysis_jobs.job_id"], ondelete="RESTRICT"),
        sa.CheckConstraint("attempt_no >= 1", name="ck_analysis_attempts_attempt_no"),
        sa.CheckConstraint("status <> 'pending'", name="ck_analysis_attempts_started"),
        sa.CheckConstraint(
            "(status = 'running' AND finished_at IS NULL) OR "
            "(status <> 'running' AND finished_at IS NOT NULL AND finished_at >= started_at)",
            name="ck_analysis_attempts_timestamps",
        ),
    )

def downgrade() -> None:
    op.drop_table("analysis_attempts")