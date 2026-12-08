import json
from pathlib import Path

import pytest

from school_lab.similarity.configuration import load_assignments, load_config
from school_lab.similarity.profiling import run_profiling

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def inputs(tmp_path: Path):
    rows = [{"submission_id": sid, "student_id": sid, "assignment_id": "squares", "family_id": "fixture", "source": source}
            for sid, source in [("query", "x=1\n"), ("copy", "x=1\n"), ("zero", "y=2\n"), ("bad", "def broken(:\n")]]
    def run(query_ids=None, limit=5):
        path = tmp_path / "corpus.jsonl"
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding="utf-8")
        return run_profiling(path, load_assignments(DATA / "lab2_assignments.json"), load_config(DATA / "lab2_config.json"), ["query"] if query_ids is None else query_ids, limit)
    return rows, run

def test_profiles_contain_real_function_calls_and_both_strategies(inputs) -> None:
    _, run = inputs
    result = run()
    assert result["profiler"] == "cProfile" and result["cache"] == "disabled"
    assert result["top_k_equivalent"] and set(result["invalid_sources"]) == {"bad"}
    assert result["profiles"]["full"]["comparisons"] == 3
    assert result["profiles"]["indexed"]["comparisons"] == 1
    for profile in result["profiles"].values():
        assert profile["total_calls"] >= profile["primitive_calls"] > 0
        assert profile["profile_total_seconds"] >= 0
        names = {row["function"] for row in profile["project_functions"]}
        assert {"top_k", "source_tokens", "compare_sources"} <= names
        assert all(row["calls"] > 0 and row["cumulative_seconds"] >= row["self_seconds"] >= 0 for row in profile["project_functions"])
    assert "_top_k_indexed" in {r["function"] for r in result["profiles"]["indexed"]["project_functions"]}

def test_report_limits_rankings_and_keeps_function_locations(inputs) -> None:
    _, run = inputs
    result = run(limit=2)
    for profile in result["profiles"].values():
        assert len(profile["top_by_self"]) == len(profile["top_by_cumulative"]) == 2
        for row in profile["project_functions"]:
            assert row["file"] and row["line"] > 0
        values = [r["cumulative_seconds"] for r in profile["top_by_cumulative"]]
        assert values == sorted(values, reverse=True)
    assert "not ordinary benchmark" in result["timing_note"]

def test_profile_preserves_top_k_results(inputs) -> None:
    _, run = inputs
    result = run()
    full, = result["profiles"]["full"]["query_results"]
    indexed, = result["profiles"]["indexed"]["query_results"]
    assert full["matches"] == indexed["matches"]
    assert full["issues"] == indexed["issues"]
    assert [m["submission_id"] for m in full["matches"]] == ["copy", "zero"]

@pytest.mark.parametrize("queries", [[], ["missing"], ["bad"], ["query", "query"]])
def test_invalid_queries_are_rejected(inputs, queries) -> None:
    _, run = inputs
    with pytest.raises(ValueError, match="запросы"):
        run(queries)

@pytest.mark.parametrize("limit", [0, -1, True])
def test_invalid_function_limit_is_rejected(inputs, limit) -> None:
    _, run = inputs
    with pytest.raises(ValueError, match="Лимит"):
        run(limit=limit)

def test_duplicate_ids_are_rejected(inputs) -> None:
    rows, run = inputs
    rows.append(dict(rows[0]))
    with pytest.raises(ValueError, match="submission_id"):
        run()