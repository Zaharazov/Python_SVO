from dataclasses import FrozenInstanceError, replace
from datetime import datetime

import pytest

from school_lab.models import DecisionOutcome, TeacherDecision

@pytest.mark.parametrize("outcome", list(DecisionOutcome))
def test_decision_preserves_explicit_human_outcome(outcome) -> None:
    decision = TeacherDecision("decision-1", "report-1", "teacher-1", outcome, "Обоснование преподавателя")
    assert decision.outcome == outcome and decision.created_at.utcoffset() is not None
    with pytest.raises(FrozenInstanceError):
        decision.rationale = "changed"

@pytest.mark.parametrize("rationale", ["", " ", "\t\n\r", "\u00a0"])
def test_policy_violation_requires_substantive_rationale(rationale) -> None:
    with pytest.raises(ValueError, match="обоснование"):
        TeacherDecision("decision", "report", "teacher", DecisionOutcome.POLICY_VIOLATION, rationale)

@pytest.mark.parametrize("outcome", [DecisionOutcome.NO_ISSUE, DecisionOutcome.NEEDS_CLARIFICATION])
def test_other_outcomes_allow_empty_rationale(outcome) -> None:
    assert TeacherDecision("decision", "report", "teacher", outcome, "").rationale == ""

@pytest.mark.parametrize("changes", [
    {"decision_id": " "}, {"report_id": ""}, {"teacher_id": "\t"},
    {"outcome": "policy_violation"}, {"outcome": "automatic"}, {"rationale": None},
    {"created_at": datetime(2026, 12, 14)}, {"created_at": "2026-12-14"},
])
def test_invalid_decision_metadata_is_rejected(changes) -> None:
    original = TeacherDecision("decision", "report", "teacher", DecisionOutcome.NO_ISSUE, "")
    with pytest.raises(ValueError):
        replace(original, **changes)