import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from school_lab.hashing import stable_hash
from school_lab.similarity.comparison import compare_sources
from school_lab.similarity.diagnostics import run_diagnostics
from school_lab.similarity.features import template_lines

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def evaluation() -> dict:
    return {
        "method": "token-jaccard",
        "analyzer_config": json.loads((DATA / "lab2_config.json").read_text(encoding="utf-8")),
        "assignments": json.loads((DATA / "lab2_assignments.json").read_text(encoding="utf-8")),
        "threshold": 1 / 15,
        "threshold_selection": "max_f1_on_tuning; larger_threshold_on_tie",
        "corpus_hash": "fixture-corpus", "pairs_hash": "fixture-pairs",
        "evaluation_metrics": {"f1_defined": 1.0},
    }

def test_four_cases_are_separate_and_have_known_provenance(evaluation: dict) -> None:
    result = run_diagnostics(evaluation)
    assert result["summary"] == {"cases": 4, "baseline_errors": 3, "ablation_errors": 1}
    assert "not_evaluation_metrics" in result["scope"]
    for case in result["cases"]:
        assert case["origin"] and case["explanation"]
        left, right = case["provenance"]["left"], case["provenance"]["right"]
        assert left["student_id"] != right["student_id"]
        assert (left["family_id"] == right["family_id"]) == case["derivation_relation"]
        assert (right["parent_id"] == left["submission_id"]) == case["derivation_relation"]

def test_restructured_derivative_can_be_missed(evaluation: dict) -> None:
    case = run_diagnostics(evaluation)["cases"][0]
    outcome, = case["outcomes"]
    assert case["derivation_relation"] is True
    assert outcome["score"] == 0.0
    assert outcome["review_required"] is False and outcome["error_kind"] == "fn"

def test_independent_identical_solution_can_trigger_false_positive(evaluation: dict) -> None:
    case = run_diagnostics(evaluation)["cases"][1]
    outcome, = case["outcomes"]
    assert case["derivation_relation"] is False
    assert case["left_source"] == case["right_source"]
    assert outcome["score"] == 1.0 and outcome["error_kind"] == "fp"

def test_template_ablation_is_explicitly_a_different_configuration(evaluation: dict) -> None:
    case = run_diagnostics(evaluation)["cases"][2]
    baseline, ablation = case["outcomes"]
    assert case["template_only"]
    assert baseline["exclude_template"] and baseline["score"] == 0.0
    assert baseline["error_kind"] is None
    assert not ablation["exclude_template"] and ablation["error_kind"] == "fp"
    assert ablation["configuration"] == "template_exclusion_disabled"
    assert baseline["threshold"] == ablation["threshold"] == evaluation["threshold"]

def test_similar_independent_solutions_trigger_fp_after_template_exclusion(evaluation: dict) -> None:
    result = run_diagnostics(evaluation)
    case = next(c for c in result["cases"] if c["case_id"] == "independent_similar_with_template")
    outcome, = case["outcomes"]
    assert not case["derivation_relation"] and not case["template_only"]
    assert case["left_source"] != case["right_source"]
    assert outcome["configuration"] == "baseline" and outcome["exclude_template"]
    assert outcome["left_template_lines"] == outcome["right_template_lines"] == (1,)
    assert outcome["score"] == pytest.approx(8 / 35)
    assert outcome["score"] >= evaluation["threshold"]
    assert outcome["review_required"] is True and outcome["error_kind"] == "fp"
    template = result["allowed_template"]["source"]
    residual = compare_sources(
        case["left_source"].removeprefix(template), case["right_source"].removeprefix(template),
    )
    assert outcome["score"] == residual.score
    assert outcome["evidence"]
    for item in outcome["evidence"]:
        assert item["left_lines"][0] > 1 and item["right_lines"][0] > 1

def test_input_report_and_threshold_are_not_modified(evaluation: dict) -> None:
    original = copy.deepcopy(evaluation)
    result = run_diagnostics(evaluation)
    assert evaluation == original
    assert result["source_evaluation_hash"] == stable_hash(original)
    assert result["threshold"] == original["threshold"]

def test_outcomes_are_computed_without_forcing_three_errors(evaluation: dict) -> None:
    evaluation["threshold"] = 1.000001
    result = run_diagnostics(evaluation)
    assert result["summary"] == {"cases": 4, "baseline_errors": 1, "ablation_errors": 0}
    assert result["threshold"] == 1.000001

def test_evidence_keeps_original_coordinates_and_template_policy(evaluation: dict) -> None:
    result = run_diagnostics(evaluation)
    template = result["allowed_template"]["source"]
    for case in result["cases"]:
        for outcome in case["outcomes"]:
            for item in outcome["evidence"]:
                for side in ("left", "right"):
                    source = case[side + "_source"]
                    first, last = item[side + "_lines"]
                    assert 1 <= first <= last <= len(source.splitlines())
                    if outcome["exclude_template"]:
                        assert not template_lines(source, template).intersection(range(first, last + 1))

@pytest.mark.parametrize("threshold", [float("nan"), float("inf"), -1.0, True])
def test_invalid_threshold_is_rejected(evaluation: dict, threshold) -> None:
    evaluation["threshold"] = threshold
    with pytest.raises((ValueError, ValidationError)):
        run_diagnostics(evaluation)

def test_report_without_selected_threshold_is_rejected(evaluation: dict) -> None:
    del evaluation["threshold"]
    with pytest.raises(ValidationError):
        run_diagnostics(evaluation)