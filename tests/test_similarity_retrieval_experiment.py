import json
from itertools import count
from pathlib import Path
from unittest.mock import patch

import pytest

from school_lab.similarity import retrieval_experiment as experiment
from school_lab.similarity.configuration import load_assignments, load_config

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def inputs(tmp_path: Path):
    rows = [{"submission_id": sid, "student_id": student, "assignment_id": assignment,
             "family_id": "fixture", "source": source}
            for sid, student, assignment, source in [
                ("query", "alice", "squares", "x=1\n"),
                ("copy", "bob", "squares", "x=1\n"),
                ("copy2", "carol", "squares", "x=1\n"),
                ("zero", "dave", "squares", "y=2\n"),
                ("empty", "erin", "squares", ""),
                ("bad", "frank", "squares", "def broken(:\n"),
                ("repeat", "alice", "squares", "x=1\n"),
                ("other", "george", "other-task", "x=1\n"),
            ]]
    def run(query_ids=None, repeats=3):
        path = tmp_path / "corpus.jsonl"
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding="utf-8")
        return experiment.run_retrieval_experiment(
            path, load_assignments(DATA / "lab2_assignments.json"),
            load_config(DATA / "lab2_config.json"), ["query"] if query_ids is None else query_ids, repeats,
        )
    return rows, run

def test_recall_reference_excludes_zero_scores_and_domain_mismatches(inputs) -> None:
    _, run = inputs
    result = run()
    recall, = result["candidate_recall_rows"]
    assert recall["reference_ids"] == recall["candidate_ids"] == ["copy", "copy2"]
    assert recall["lost_ids"] == [] and result["candidate_recall"] == 1.0
    assert result["service"]["full"]["comparisons_runs"] == [5, 5, 5]
    assert result["service"]["indexed"]["comparisons_runs"] == [2, 2, 2]
    assert result["top_k_equivalent"] is True
    assert set(result["invalid_sources"]) == {"bad"}
    assert result["cache"] == "disabled"
    assert result["index_versions_by_query"]["query"]

def test_no_positive_reference_has_undefined_recall(inputs) -> None:
    rows, run = inputs
    rows[0]["source"] = ""
    result = run()
    assert result["candidate_recall"] is None
    assert result["candidate_recall_rows"][0]["reference_count"] == 0

def test_recall_is_calculated_from_observed_candidate_losses(inputs) -> None:
    _, run = inputs
    original = experiment.TokenIndex
    class DroppingIndex(original):
        def candidate_ids(self, query_id):
            return super().candidate_ids(query_id) - {"copy2"}
    with patch.object(experiment, "TokenIndex", DroppingIndex):
        result = run()
    assert result["candidate_recall"] == 0.5
    assert result["candidate_recall_rows"][0]["lost_ids"] == ["copy2"]

def test_timing_phases_and_speedup_use_recorded_durations(inputs) -> None:
    _, run = inputs
    ticks = count(0.0, 0.125)
    with patch.object(experiment, "perf_counter", side_effect=lambda: next(ticks)):
        result = run()
    assert result["prepared_index"]["medians"] == {
        "features_seconds": 0.125, "index_build_seconds": 0.125, "lookup_filter_seconds": 0.125,
    }
    assert result["service"]["full"]["seconds_runs"] == [0.125] * 3
    assert result["service"]["indexed"]["seconds_runs"] == [0.125] * 3
    assert result["speedup_full_over_indexed"] == 1.0
    assert "not_a_breakdown" in result["prepared_index"]["scope"]

@pytest.mark.parametrize("queries", [[], ["missing"], ["bad"], ["query", "query"]])
def test_invalid_query_set_is_rejected(inputs, queries) -> None:
    _, run = inputs
    with pytest.raises(ValueError, match="запросы"):
        run(queries)

@pytest.mark.parametrize("repeats", [0, 1, 2, True])
def test_requires_three_repeats(inputs, repeats) -> None:
    _, run = inputs
    with pytest.raises(ValueError, match="три повтора"):
        run(repeats=repeats)

def test_duplicate_corpus_id_is_rejected(inputs) -> None:
    rows, run = inputs
    rows.append(dict(rows[0]))
    with pytest.raises(ValueError, match="submission_id"):
        run()

def test_prepared_corpus_experiment_preserves_top_k() -> None:
    result = experiment.run_retrieval_experiment(
        DATA / "lab2_submissions.jsonl", load_assignments(DATA / "lab2_assignments.json"),
        load_config(DATA / "lab2_config.json"),
    )
    assert len(result["query_ids"]) == len(result["candidate_recall_rows"]) == 30
    assert result["candidate_recall"] == 1.0 and result["top_k_equivalent"]
    assert len(result["prepared_index"]["runs"]) == 3
    assert len(result["index_versions_by_query"]) == 30