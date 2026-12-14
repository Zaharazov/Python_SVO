from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from dataclasses import asdict

class DecisionOutcome(StrEnum):
    NO_ISSUE = "no_issue"
    NEEDS_CLARIFICATION = "needs_clarification"
    POLICY_VIOLATION = "policy_violation"

@dataclass(frozen=True, slots=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: DecisionOutcome
    rationale: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        for value in (self.decision_id, self.report_id, self.teacher_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Идентификаторы решения, отчёта и преподавателя обязательны")
        if not isinstance(self.outcome, DecisionOutcome):
            raise ValueError("Недопустимый outcome")
        if not isinstance(self.rationale, str):
            raise ValueError("Обоснование должно быть строкой")
        if self.outcome == DecisionOutcome.POLICY_VIOLATION and not self.rationale.strip():
            raise ValueError("Для policy_violation требуется непустое обоснование")
        if not isinstance(self.created_at, datetime) or self.created_at.utcoffset() is None:
            raise ValueError("Время решения должно содержать часовой пояс")

@dataclass(frozen=True, slots=True)
class AIDeclaration:
    used: bool
    tool: str | None
    purpose: str | None
    verified_by_student: bool

@dataclass(frozen=True, slots=True)
class Submission:
    schema_version: int
    submission_id: str
    student_id: str
    assignment_id: str
    submitted_at: str
    text: str
    code: str
    template_id: str | None
    ai_declaration: AIDeclaration

@dataclass(frozen=True, slots=True)
class Assignment:
    assignment_id: str
    allowed_template: str
    requirements: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class Evidence:
    submission_id: str
    field: Literal["text", "code"]
    start_line: int
    end_line: int

@dataclass(frozen=True, slots=True)
class Finding:
    kind: Literal["similarity", "rubric_feedback", "processing_error"]
    score: float | None
    evidence: tuple[Evidence, ...]
    explanation: str

@dataclass(frozen=True, slots=True)
class AnalysisReport:
    report_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    analyzer_version: str
    config_hash: str
    findings: tuple[Finding, ...]
    created_at: str
    review_required: bool

@dataclass(frozen=True, slots=True)
class AnalysisContext:
    assignment: Assignment
    mode: Literal["baseline", "stub"] = "baseline"
    config_version: str = "1"

    def config_payload(self) -> dict[str, object]:
        return {"assignment": asdict(self.assignment), "mode": self.mode, "config_version": self.config_version}