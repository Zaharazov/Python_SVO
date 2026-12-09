import json
import subprocess
import sys
from pathlib import Path

import pytest

from school_lab.similarity.cli import main

DATA = Path(__file__).parent.parent / "data"

def arguments(tmp_path: Path, command: str = "compare") -> list[str]:
    args = [command, "--corpus", str(DATA / "lab2_submissions.jsonl"),
            "--assignments", str(DATA / "lab2_assignments.json"),
            "--config", str(DATA / "lab2_config.json"),
            "--output", str(tmp_path / "result.jsonl")]
    if command == "compare":
        args += ["--pairs", str(DATA / "lab2_pairs.jsonl")]
    else:
        args += ["--submission-id", "tuning-0-0"]
    return args

def read_output(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "result.jsonl").read_text(encoding="utf-8").splitlines()]

def test_compare_exports_all_prepared_pairs(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert main(arguments(tmp_path)) == 0
    rows = read_output(tmp_path)
    assert len(rows) == 204
    exact = next(r for r in rows if (r["left"], r["right"]) == ("tuning-0-0", "tuning-0-1"))
    assert exact["score"] == 1.0 and exact["evidence"]
    assert exact["left_provenance"]["template"]["version"] == "1"
    assert len(exact["left_provenance"]["source_hash"]) == 64
    assert exact["analyzer_config"]["shingle_size"] == 3
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"accepted": 30, "duplicates": 0, "errors": 0, "comparisons": 204}

def test_top_k_uses_config_and_excludes_query_and_same_student(tmp_path: Path) -> None:
    assert main(arguments(tmp_path, "top-k")) == 0
    result, = read_output(tmp_path)
    assert result["query_id"] == "tuning-0-0"
    assert len(result["matches"]) == 3
    assert not {m["submission_id"] for m in result["matches"]} & {"tuning-0-0", "tuning-0-4"}
    assert result["query_provenance"]["template"]["template_id"] == "iterable"
    assert all(m["provenance"]["source_hash"] for m in result["matches"])

def test_module_entry_point(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-m", "school_lab.similarity", *arguments(tmp_path, "top-k"), "--k", "1"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert len(read_output(tmp_path)[0]["matches"]) == 1

def test_bad_import_record_is_reported_and_valid_records_are_processed(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    corpus = tmp_path / "corpus.jsonl"
    valid = (DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8")
    corpus.write_text('{broken\n' + valid, encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[args.index("--corpus") + 1] = str(corpus)
    assert main(args) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["line_no"] == 1
    assert json.loads(captured.out)["accepted"] == 30
    assert read_output(tmp_path)[0]["matches"]

def test_duplicate_and_conflict_do_not_overwrite_submission(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rows = [json.loads(line) for line in (DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(''.join(json.dumps(r) + '\n' for r in rows + [rows[0], {**rows[0], "source": "changed = 1\n"}]), encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[args.index("--corpus") + 1] = str(corpus)
    assert main(args) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["duplicates"] == 1
    assert json.loads(captured.err)["code"] == "conflict"
    assert read_output(tmp_path)[0]["matches"][0]["comparison"]["score"] == 1.0

def test_pair_errors_are_exported_and_reading_continues(tmp_path: Path) -> None:
    pairs = tmp_path / "pairs.jsonl"
    pairs.write_text('{broken\n' + json.dumps({"left": "missing", "right": "tuning-0-1"}) + '\n' + json.dumps({"left": "tuning-0-0", "right": "tuning-0-4"}) + '\n' + json.dumps({"left": "tuning-0-0", "right": "tuning-0-1"}) + '\n', encoding="utf-8")
    args = arguments(tmp_path)
    args[args.index("--pairs") + 1] = str(pairs)
    assert main(args) == 1
    rows = read_output(tmp_path)
    assert [r["status"] for r in rows] == ["error", "error", "error", "ok"]
    assert [r["line_no"] for r in rows[:3]] == [1, 2, 3]
    assert rows[-1]["score"] == 1.0

def test_empty_and_invalid_sources_have_explicit_results(tmp_path: Path) -> None:
    original = json.loads((DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    rows = [{**original, "submission_id": sid, "student_id": sid, "source": source}
            for sid, source in [("a", ""), ("b", ""), ("bad", "def broken(:\n")]]
    corpus, pairs = tmp_path / "corpus.jsonl", tmp_path / "pairs.jsonl"
    corpus.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding="utf-8")
    pairs.write_text(json.dumps({"left": "a", "right": "b"}) + '\n' + json.dumps({"left": "a", "right": "bad"}) + '\n', encoding="utf-8")
    args = arguments(tmp_path)
    args[args.index("--corpus") + 1] = str(corpus)
    args[args.index("--pairs") + 1] = str(pairs)
    assert main(args) == 1
    first, second = read_output(tmp_path)
    assert first["status"] == "insufficient_data" and first["score"] is None
    assert second["status"] == "invalid_source" and second["score"] is None

@pytest.mark.parametrize("option,value", [("--k", "0"), ("--submission-id", "missing")])
def test_fatal_top_k_error_does_not_create_output(tmp_path: Path, option: str, value: str) -> None:
    args = arguments(tmp_path, "top-k")
    if option in args:
        args[args.index(option) + 1] = value
    else:
        args += [option, value]
    assert main(args) == 2
    assert not (tmp_path / "result.jsonl").exists()

def test_input_cannot_be_overwritten(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text("keep input", encoding="utf-8")
    args = arguments(tmp_path)
    args[args.index("--corpus") + 1] = str(corpus)
    args[args.index("--output") + 1] = str(corpus)
    assert main(args) == 2
    assert corpus.read_text(encoding="utf-8") == "keep input"

def test_configuration_error_does_not_create_output(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"method": "ast"}', encoding="utf-8")
    args = arguments(tmp_path)
    args[args.index("--config") + 1] = str(config)
    assert main(args) == 2
    assert not (tmp_path / "result.jsonl").exists()

def test_missing_pair_file_does_not_destroy_previous_output(tmp_path: Path) -> None:
    output = tmp_path / "result.jsonl"
    output.write_text("previous result", encoding="utf-8")
    args = arguments(tmp_path)
    args[args.index("--pairs") + 1] = str(tmp_path / "missing.jsonl")
    assert main(args) == 2
    assert output.read_text(encoding="utf-8") == "previous result"
    assert list(tmp_path.iterdir()) == [output]

def test_different_template_versions_are_exported_with_own_provenance(tmp_path: Path) -> None:
    assignments = json.loads((DATA / "lab2_assignments.json").read_text(encoding="utf-8"))
    templates = assignments["assignments"][0]["templates"]
    templates[0]["source"] = "import math\n"
    templates.append({**templates[0], "version": "2", "source": "import sys\n"})
    catalog = tmp_path / "assignments.json"
    catalog.write_text(json.dumps(assignments), encoding="utf-8")
    original = json.loads((DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    corpus = tmp_path / "corpus.jsonl"
    rows = [{**original, "submission_id": sid, "student_id": sid, "source": source, "template_version": version}
            for sid, source, version in [("a", "import math\nx = 1\n", "1"), ("b", "import sys\nx = 1\n", "2")]]
    corpus.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding="utf-8")
    pairs = tmp_path / "pairs.jsonl"
    pairs.write_text(json.dumps({"left": "a", "right": "b"}) + '\n', encoding="utf-8")
    args = arguments(tmp_path)
    for option, path in [("--corpus", corpus), ("--pairs", pairs), ("--assignments", catalog)]:
        args[args.index(option) + 1] = str(path)
    assert main(args) == 0
    result, = read_output(tmp_path)
    assert result["score"] == 1.0
    assert result["left_provenance"]["template"]["version"] == "1"
    assert result["right_provenance"]["template"]["version"] == "2"
    assert result["evidence"][0]["left_lines"] == result["evidence"][0]["right_lines"] == [2, 2]

def test_indexed_top_k_exports_strategy_and_index_version(tmp_path: Path) -> None:
    args = arguments(tmp_path, "top-k")
    assert main(args + ["--strategy", "full"]) == 0
    full, = read_output(tmp_path)
    assert main(args + ["--strategy", "indexed"]) == 0
    indexed, = read_output(tmp_path)
    assert indexed["strategy"] == "indexed" and full["strategy"] == "full"
    assert len(indexed["index_version"]) == 64
    assert full["index_version"] is None
    assert indexed["matches"] == full["matches"]
    assert indexed["issues"] == full["issues"]
    assert indexed["comparisons"] <= full["comparisons"]

def test_indexed_cli_reports_invalid_candidate_and_keeps_zero_candidate(tmp_path: Path) -> None:
    original = json.loads((DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    corpus = tmp_path / "corpus.jsonl"
    rows = [{**original, "submission_id": sid, "student_id": sid, "source": source}
            for sid, source in [("query", "x=1\n"), ("zero", "y=2\n"), ("bad", "def broken(:\n")]]
    corpus.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[args.index("--corpus") + 1] = str(corpus)
    args[args.index("--submission-id") + 1] = "query"
    assert main(args + ["--strategy", "indexed"]) == 1
    result, = read_output(tmp_path)
    assert result["matches"][0]["submission_id"] == "zero"
    assert result["matches"][0]["comparison"]["score"] == 0.0
    assert result["issues"][0]["status"] == "invalid_source"
    assert result["comparisons"] == 0

def test_invalid_strategy_is_rejected_by_cli(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as error:
        main(arguments(tmp_path, "top-k") + ["--strategy", "unknown"])
    assert error.value.code == 2
    assert not (tmp_path / "result.jsonl").exists()

def test_evaluate_command_saves_threshold_metrics_and_errors(tmp_path: Path) -> None:
    args = arguments(tmp_path)
    args[0] = "evaluate"
    args += ["--split", str(DATA / "lab2_split.json")]
    assert main(args) == 0
    report, = read_output(tmp_path)
    assert report["threshold"] is not None
    assert report["evaluation_metrics"]["abstention_rate"] == 0.0
    assert {"tp", "fp", "fn", "tn", "precision", "recall_defined", "f1_defined"} <= report["evaluation_metrics"].keys()
    assert sum(len(rows) for rows in report["results"].values()) == 204
    assert "errors" in report and "corpus_hash" in report

def test_evaluate_rejects_leakage_without_overwriting_output(tmp_path: Path) -> None:
    split = json.loads((DATA / "lab2_split.json").read_text(encoding="utf-8"))
    split["evaluation"]["family_ids"].append(split["tuning"]["family_ids"][0])
    path = tmp_path / "split.json"
    path.write_text(json.dumps(split), encoding="utf-8")
    output = tmp_path / "result.jsonl"
    output.write_text("previous result", encoding="utf-8")
    args = arguments(tmp_path)
    args[0] = "evaluate"
    assert main(args + ["--split", str(path)]) == 2
    assert output.read_text(encoding="utf-8") == "previous result"

def test_evaluate_cannot_overwrite_split_file(tmp_path: Path) -> None:
    path = tmp_path / "split.json"
    original = (DATA / "lab2_split.json").read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    args = arguments(tmp_path)
    args[0] = "evaluate"
    args[args.index("--output") + 1] = str(path)
    assert main(args + ["--split", str(path)]) == 2
    assert path.read_text(encoding="utf-8") == original

def test_retrieval_experiment_cli_exports_recall_timings_and_versions(tmp_path: Path) -> None:
    args = arguments(tmp_path, "top-k")
    args[0] = "retrieval-experiment"
    assert main(args) == 0
    result, = read_output(tmp_path)
    assert result["candidate_recall"] == 1.0
    assert result["query_ids"] == ["tuning-0-0"]
    assert result["top_k_equivalent"]
    assert len(result["service"]["full"]["seconds_runs"]) == 3
    assert result["index_versions_by_query"]["tuning-0-0"]

def test_retrieval_experiment_cli_preserves_output_on_invalid_query(tmp_path: Path) -> None:
    output = tmp_path / "result.jsonl"
    output.write_text("previous result", encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[0] = "retrieval-experiment"
    args[args.index("--submission-id") + 1] = "missing"
    assert main(args) == 2
    assert output.read_text(encoding="utf-8") == "previous result"

def test_retrieval_experiment_cli_cannot_overwrite_input(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    original = (DATA / "lab2_config.json").read_text(encoding="utf-8")
    config_path.write_text(original, encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[0] = "retrieval-experiment"
    args[args.index("--config") + 1] = str(config_path)
    args[args.index("--output") + 1] = str(config_path)
    assert main(args) == 2
    assert config_path.read_text(encoding="utf-8") == original

def test_diagnostics_cli_uses_saved_evaluation_without_changing_it(tmp_path: Path) -> None:
    args = arguments(tmp_path)
    args[0] = "evaluate"
    assert main(args + ["--split", str(DATA / "lab2_split.json")]) == 0
    evaluation_path = tmp_path / "result.jsonl"
    original = evaluation_path.read_bytes()
    evaluation = json.loads(original)
    output = tmp_path / "diagnostics.json"
    assert main(["diagnostics", "--evaluation", str(evaluation_path), "--output", str(output)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["threshold"] == evaluation["threshold"]
    assert result["summary"] == {"cases": 4, "baseline_errors": 3, "ablation_errors": 1}
    assert evaluation_path.read_bytes() == original

def test_diagnostics_cli_rejects_missing_threshold_without_overwriting_output(tmp_path: Path) -> None:
    evaluation_path = tmp_path / "evaluation.json"
    evaluation_path.write_text('{}', encoding="utf-8")
    output = tmp_path / "diagnostics.json"
    output.write_text("previous result", encoding="utf-8")
    assert main(["diagnostics", "--evaluation", str(evaluation_path), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == "previous result"

def test_diagnostics_cli_cannot_overwrite_evaluation(tmp_path: Path) -> None:
    path = tmp_path / "evaluation.json"
    path.write_text("keep input", encoding="utf-8")
    assert main(["diagnostics", "--evaluation", str(path), "--output", str(path)]) == 2
    assert path.read_text(encoding="utf-8") == "keep input"

def test_profile_cli_saves_function_statistics(tmp_path: Path) -> None:
    args = arguments(tmp_path, "top-k")
    args[0] = "profile"
    assert main(args + ["--limit", "5"]) == 0
    report, = read_output(tmp_path)
    assert report["profiler"] == "cProfile" and report["top_k_equivalent"]
    assert report["query_ids"] == ["tuning-0-0"]
    assert len(report["profiles"]["indexed"]["top_by_cumulative"]) == 5
    assert report["profiles"]["full"]["comparisons"] == 28

def test_profile_cli_invalid_query_preserves_output(tmp_path: Path) -> None:
    output = tmp_path / "result.jsonl"
    output.write_text("previous result", encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[0] = "profile"
    args[args.index("--submission-id") + 1] = "missing"
    assert main(args) == 2
    assert output.read_text(encoding="utf-8") == "previous result"

def test_profile_cli_cannot_overwrite_input(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    original = (DATA / "lab2_config.json").read_text(encoding="utf-8")
    config_path.write_text(original, encoding="utf-8")
    args = arguments(tmp_path, "top-k")
    args[0] = "profile"
    args[args.index("--config") + 1] = str(config_path)
    args[args.index("--output") + 1] = str(config_path)
    assert main(args) == 2
    assert config_path.read_text(encoding="utf-8") == original

def test_scaling_benchmark_cli_saves_separate_time_and_memory_runs(tmp_path: Path) -> None:
    output = tmp_path / "scaling.json"
    assert main(["scaling-benchmark", "--sizes", "3", "5", "--seed", "42", "--config", str(DATA / "lab2_config.json"), "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["seed"] == 42 and report["repeats"] == 3
    assert [r["records"] for r in report["measurements"]] == [3, 5]
    assert report["time_and_memory_separate_runs"]

def test_scaling_benchmark_cli_cannot_overwrite_config(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    original = (DATA / "lab2_config.json").read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    assert main(["scaling-benchmark", "--config", str(path), "--output", str(path)]) == 2
    assert path.read_text(encoding="utf-8") == original