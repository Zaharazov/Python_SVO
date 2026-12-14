from alembic import op
import sqlalchemy as sa

revision: str = "0003_teacher_decisions"
down_revision: str | None = "0002_analysis_attempts"
branch_labels: str | None = None
depends_on: str | None = None

def upgrade() -> None:
    op.create_table(
        "teacher_decisions",
        sa.Column("decision_id", sa.Text(), nullable=False),
        sa.Column("report_id", sa.Text(), nullable=False),
        sa.Column("teacher_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Enum(
            "no_issue", "needs_clarification", "policy_violation", name="ck_teacher_decisions_outcome",
            native_enum=False, create_constraint=True,
        ), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("decision_id"),
        sa.ForeignKeyConstraint(["report_id"], ["analysis_reports.report_id"], ondelete="RESTRICT"),
        sa.CheckConstraint("outcome <> 'policy_violation' OR rationale ~ '[^[:space:]]'",
                           name="ck_teacher_decisions_rationale"),
    )
    op.create_index("ix_teacher_decisions_report_id", "teacher_decisions", ["report_id"])

def downgrade() -> None:
    op.drop_index("ix_teacher_decisions_report_id", table_name="teacher_decisions")
    op.drop_table("teacher_decisions")