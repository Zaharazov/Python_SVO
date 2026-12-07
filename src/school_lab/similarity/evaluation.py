from collections.abc import Sequence
from math import isfinite

EvaluationRow = tuple[bool, float | None]
Metrics = dict[str, int | float | None]

def safe_ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None

def _validate_rows(rows: Sequence[EvaluationRow]) -> None:
    for label, score in rows:
        if type(label) is not bool:
            raise ValueError("Метка derivation_relation должна быть bool")
        if score is not None and (
            type(score) not in (int, float) or not isfinite(score) or not 0 <= score <= 1
        ):
            raise ValueError("Score должен быть конечным числом от 0 до 1 либо None")

def metrics(rows: Sequence[EvaluationRow], threshold: float) -> Metrics:
    if type(threshold) not in (int, float) or not isfinite(threshold) or threshold < 0:
        raise ValueError("Порог должен быть конечным неотрицательным числом")
    _validate_rows(rows)
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    abstentions = positive_abstentions = positives = 0
    for label, score in rows:
        positives += label
        if score is None:
            abstentions += 1
            positive_abstentions += label
            continue
        predicted = score >= threshold
        if label:
            counts["tp" if predicted else "fn"] += 1
        else:
            counts["fp" if predicted else "tn"] += 1
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {
        **counts,
        "precision": safe_ratio(tp, tp + fp),
        "recall_defined": safe_ratio(tp, tp + fn),
        "f1_defined": safe_ratio(2 * tp, 2 * tp + fp + fn),
        "abstention_rate": safe_ratio(abstentions, len(rows)),
        "positive_abstentions": positive_abstentions,
        "recall_all_positives": safe_ratio(tp, positives),
    }

def choose_threshold(rows: Sequence[EvaluationRow]) -> tuple[float, Metrics]:
    _validate_rows(rows)
    if not any(label and score is not None for label, score in rows):
        raise ValueError("Для выбора порога по F1 нужен положительный пример с определённым score")
    thresholds = sorted({0.0, 1.000001} | {float(score) for _, score in rows if score is not None})
    candidates = [(threshold, metrics(rows, threshold)) for threshold in thresholds]
    return max(candidates, key=lambda item: (
        item[1]["f1_defined"] if item[1]["f1_defined"] is not None else -1,
        item[0],
    ))