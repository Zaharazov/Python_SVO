import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from school_lab.similarity import experiments
from school_lab.similarity.configuration import load_assignments, load_config

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def inputs(tmp_path: Path):
    rows = []
    for part, codes in [("tuning", ["x=1\n", "x=1\n", "y=2\n"]), ("evaluation", ["x=1\n", "z=3\n", "x=1\n"])]:
        for i, code in enumerate(codes):
            rows.append({"submission_id": f"{part}-{i}", "student_id": f"{part}-{i}",
                         "assignment_id": "squares", "family_id": f"{part}-family-{i // 2}",
                         "source": code, "split": part})
    pairs = [{"left": f"{part}-0", "right": f"{part}-{i}", "split": part,
              "derivation_relation": i == 1, "template_only": False}
             for part in ("tuning", "evaluation") for i in (1, 2)]
    split = {part: {"submission_ids": [r["submission_id"] for r in rows if r["split"] == part],
                    "family_ids": [f"{part}-family-0", f"{part}-family-1"]}
             for part in ("tuning", "evaluation")}
    paths = [tmp_path / name for name in ("corpus.jsonl", "pairs.jsonl", "split.json")]
    def save():
        for path, values in zip(paths[:2], (rows, pairs)):
            path.write_text(''.join(json.dumps(r) + '\n' for r in values), encoding="utf-8")
        paths[2].write_text(json.dumps(split), encoding="utf-8")
    def run():
        save()
        return experiments.run_experiment(*paths, load_assignments(DATA / "lab2_assignments.json"), load_config(DATA / "lab2_config.json"))
    return rows, pairs, split, run

def test_tuning_selects_threshold_and_evaluation_uses_it(inputs) -> None:
    _, _, _, run = inputs
    result = run()
    assert result["threshold"] == 1.0
    assert result["tuning_metrics"]["f1_defined"] == 1.0
    assert result["evaluation_metrics"]["fp"] == result["evaluation_metrics"]["fn"] == 1
    assert result["evaluation_metrics"]["f1_defined"] == 0.0
    assert {e["kind"] for e in result["errors"]} == {"fp", "fn"}
    assert all(e["evidence"] for e in result["errors"] if e["kind"] == "fp")
    assert len(result["corpus_hash"]) == len(result["pairs_hash"]) == 64

def test_threshold_is_fixed_before_evaluation_scores_are_computed(inputs) -> None:
    _, _, _, run = inputs
    original = experiments.ComparisonService.compare
    threshold_inputs = []
    choose = experiments.choose_threshold
    def select(rows):
        threshold_inputs.append(rows)
        return choose(rows)
    def compare(service, left, right):
        if left.startswith("evaluation"):
            assert len(threshold_inputs) == 1
        return original(service, left, right)
    with patch.object(experiments, "choose_threshold", select), patch.object(experiments.ComparisonService, "compare", compare):
        run()
    assert threshold_inputs == [[(True, 1.0), (False, 0.0)]]

def test_invalid_source_is_an_abstention_not_a_dropped_pair(inputs) -> None:
    rows, _, _, run = inputs
    rows[4]["source"] = "def broken(:\n"
    result = run()
    assert len(result["results"]["evaluation"]) == 2
    abstention = next(e for e in result["errors"] if e["kind"] == "abstention")
    assert abstention["status"] == "invalid_source"
    assert abstention["review_required"] is None
    assert result["evaluation_metrics"]["abstention_rate"] == 0.5
    assert result["evaluation_metrics"]["recall_all_positives"] == 0.0

@pytest.mark.parametrize("mutation", ["family_overlap", "id_overlap", "missing_id", "wrong_family", "uncovered", "row_split", "parent"])
def test_invalid_or_leaking_split_is_rejected(inputs, mutation: str) -> None:
    rows, _, split, run = inputs
    if mutation == "family_overlap":
        split["evaluation"]["family_ids"][0] = split["tuning"]["family_ids"][0]
    elif mutation == "id_overlap":
        split["evaluation"]["submission_ids"].append("tuning-0")
    elif mutation == "missing_id":
        split["evaluation"]["submission_ids"].append("missing")
    elif mutation == "wrong_family":
        split["evaluation"]["family_ids"][0] = "unknown-family"
    elif mutation == "uncovered":
        split["evaluation"]["submission_ids"].remove("evaluation-1")
    elif mutation == "row_split":
        rows[3]["split"] = "tuning"
    else:
        rows[3]["parent_id"] = "tuning-0"
    with pytest.raises(ValueError):
        run()

@pytest.mark.parametrize("mutation", ["cross_split", "unknown_id", "duplicate", "wrong_label", "same_student", "template_conflict", "missing_label"])
def test_invalid_pair_set_is_rejected(inputs, mutation: str) -> None:
    rows, pairs, _, run = inputs
    if mutation == "cross_split":
        pairs[0]["right"] = "evaluation-1"
    elif mutation == "unknown_id":
        pairs[0]["left"] = "missing"
    elif mutation == "duplicate":
        pairs.append({**pairs[0], "left": pairs[0]["right"], "right": pairs[0]["left"]})
    elif mutation == "wrong_label":
        pairs[0]["derivation_relation"] = False
    elif mutation == "same_student":
        rows[1]["student_id"] = rows[0]["student_id"]
    elif mutation == "template_conflict":
        pairs[0]["template_only"] = True
    else:
        del pairs[0]["derivation_relation"]
    with pytest.raises((ValueError, ValidationError)):
        run()

def test_duplicate_corpus_id_is_rejected(inputs) -> None:
    rows, _, _, run = inputs
    rows.append(dict(rows[0]))
    with pytest.raises(ValueError, match="submission_id"):
        run()

def test_empty_pair_split_is_rejected(inputs) -> None:
    _, pairs, _, run = inputs
    pairs[:] = [p for p in pairs if p["split"] == "tuning"]
    with pytest.raises(ValueError, match="каждой части"):
        run()

def test_prepared_corpus_experiment_preserves_all_pairs() -> None:
    result = experiments.run_experiment(DATA / "lab2_submissions.jsonl", DATA / "lab2_pairs.jsonl", DATA / "lab2_split.json", load_assignments(DATA / "lab2_assignments.json"), load_config(DATA / "lab2_config.json"))
    assert sum(len(rows) for rows in result["results"].values()) == 204
    assert result["evaluation_metrics"]["abstention_rate"] == 0.0
    assert result["threshold_selection"].startswith("max_f1_on_tuning")
    for rows in result["results"].values():
        for row in rows:
            assert row["review_required"] == (row["score"] >= result["threshold"])