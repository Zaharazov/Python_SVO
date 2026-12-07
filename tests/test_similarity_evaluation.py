import pytest

from school_lab.similarity.evaluation import choose_threshold, metrics

def test_metrics_match_hand_calculated_example() -> None:
    rows = [(True, 0.9)] * 18 + [(False, 0.8)] * 6 + [(True, 0.2)] * 12 + [(False, 0.1)] * 4
    result = metrics(rows, 0.5)
    assert {key: result[key] for key in ("tp", "fp", "fn", "tn")} == {"tp": 18, "fp": 6, "fn": 12, "tn": 4}
    assert result["precision"] == 0.75
    assert result["recall_defined"] == 0.6
    assert result["f1_defined"] == pytest.approx(2 / 3)
    assert result["abstention_rate"] == 0.0
    assert result["positive_abstentions"] == 0
    assert result["recall_all_positives"] == 0.6

def test_score_equal_to_threshold_requires_review() -> None:
    result = metrics([(True, 0.5), (False, 0.5), (True, 0.49), (False, 0.49)], 0.5)
    assert {key: result[key] for key in ("tp", "fp", "fn", "tn")} == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}

def test_abstentions_are_separate_from_confusion_matrix() -> None:
    result = metrics([(True, None), (False, None), (True, 0.9), (False, 0.1)], 0.5)
    assert (result["tp"], result["fp"], result["fn"], result["tn"]) == (1, 0, 0, 1)
    assert result["precision"] == result["recall_defined"] == result["f1_defined"] == 1.0
    assert result["abstention_rate"] == 0.5
    assert result["positive_abstentions"] == 1
    assert result["recall_all_positives"] == 0.5

def test_empty_evaluation_has_undefined_metrics() -> None:
    assert metrics([], 0.5) == {
        "tp": 0, "fp": 0, "fn": 0, "tn": 0,
        "precision": None, "recall_defined": None, "f1_defined": None,
        "abstention_rate": None, "positive_abstentions": 0, "recall_all_positives": None,
    }

def test_all_abstentions_remain_visible() -> None:
    result = metrics([(True, None), (False, None)], 0.5)
    assert result["abstention_rate"] == 1.0
    assert result["positive_abstentions"] == 1
    assert result["recall_all_positives"] == 0.0
    assert result["precision"] is result["recall_defined"] is result["f1_defined"] is None

def test_no_predicted_positives_has_undefined_precision() -> None:
    result = metrics([(True, 0.2), (False, 0.1)], 0.5)
    assert result["precision"] is None
    assert result["recall_defined"] == result["f1_defined"] == 0.0

def test_no_actual_positives_has_undefined_recall() -> None:
    result = metrics([(False, 0.1)], 0.5)
    assert result["precision"] is result["recall_defined"] is result["f1_defined"] is None
    assert result["recall_all_positives"] is None

def test_threshold_above_one_can_disable_all_review_signals() -> None:
    result = metrics([(True, 1.0), (False, 1.0)], 1.000001)
    assert (result["tp"], result["fp"], result["fn"], result["tn"]) == (0, 0, 1, 1)

def test_threshold_zero_includes_zero_scores() -> None:
    result = metrics([(True, 0.0), (False, 0.0)], 0.0)
    assert result["tp"] == result["fp"] == 1

def test_choose_threshold_maximizes_f1() -> None:
    rows = [(True, 0.9), (True, 0.8), (False, 0.7), (False, 0.1)]
    threshold, result = choose_threshold(rows)
    assert threshold == 0.8
    assert result["f1_defined"] == 1.0
    assert result == metrics(rows, threshold)

def test_equal_f1_chooses_larger_threshold() -> None:
    rows = [(True, 0.9), (False, 0.8), (False, 0.8), (True, 0.7)]
    threshold, result = choose_threshold(rows)
    assert metrics(rows, 0.7)["f1_defined"] == metrics(rows, 0.9)["f1_defined"]
    assert threshold == 0.9
    assert result["f1_defined"] == pytest.approx(2 / 3)

def test_threshold_selection_is_independent_of_row_order() -> None:
    rows = [(True, 0.8), (False, 0.5), (True, None), (True, 0.9), (False, 0.2)]
    assert choose_threshold(rows) == choose_threshold(tuple(reversed(rows)))

@pytest.mark.parametrize("rows", [[], [(True, None)], [(False, 0.9)], [(True, None), (False, 0.2)]])
def test_threshold_is_not_invented_when_f1_cannot_be_calibrated(rows) -> None:
    with pytest.raises(ValueError, match="положительный пример"):
        choose_threshold(rows)

@pytest.mark.parametrize("label,score", [
    (1, 0.5), ("true", 0.5), (True, -0.1), (True, 1.1),
    (True, float("nan")), (True, float("inf")), (True, "0.5"), (True, False),
])
def test_invalid_labels_and_scores_are_rejected(label, score) -> None:
    with pytest.raises(ValueError):
        metrics([(label, score)], 0.5)
    with pytest.raises(ValueError):
        choose_threshold([(label, score)])

@pytest.mark.parametrize("threshold", [-0.1, float("nan"), float("inf"), "0.5", True])
def test_invalid_threshold_is_rejected(threshold) -> None:
    with pytest.raises(ValueError, match="Порог"):
        metrics([(True, 0.9)], threshold)