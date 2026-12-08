import json
import tracemalloc
from pathlib import Path
from unittest.mock import patch

import pytest

from school_lab.similarity import benchmark
from school_lab.similarity.cli import main
from school_lab.similarity.comparison import compare_sources
from school_lab.similarity.configuration import AnalyzerConfig, load_config

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def config() -> AnalyzerConfig:
    return load_config(DATA / "lab2_config.json")

def test_all_unordered_pairs_are_compared_on_every_repeat(config: AnalyzerConfig) -> None:
    compared = []
    original = benchmark.ComparisonService.compare

    def compare(service, left, right):
        compared.append((left, right))
        return original(service, left, right)

    with patch.object(benchmark.ComparisonService, "compare", compare):
        result = benchmark.run_benchmark(config, sizes=[3], repeats=2)
    expected = [("load-0", "load-1"), ("load-0", "load-2"), ("load-1", "load-2")]
    assert compared == expected * 2
    measurement, = result["measurements"]
    assert measurement["comparisons_runs"] == [3, 3]
    assert measurement["expected_comparisons"] == 3

def test_report_counts_times_and_environment(config: AnalyzerConfig) -> None:
    result = benchmark.run_benchmark(config, sizes=[2, 4], repeats=2)
    assert [m["records"] for m in result["measurements"]] == [2, 4]
    assert [m["comparisons_runs"] for m in result["measurements"]] == [[1, 1], [6, 6]]
    assert result["cache"] == "disabled" and result["synthetic_load_only"] is True
    assert result["environment"]["python"] and result["environment"]["platform"]
    assert result["analyzer_config"] == config.model_dump()
    for measurement in result["measurements"]:
        assert len(measurement["seconds_runs"]) == 2
        assert all(t >= 0 for t in measurement["seconds_runs"])

def test_preparation_is_outside_timer_and_median_uses_all_repeats(config: AnalyzerConfig) -> None:
    events = []
    prepare = benchmark._prepare
    ticks = iter([10.0, 10.5, 20.0, 20.25, 30.0, 30.125])

    def prepare_corpus(size, settings):
        events.append("prepare")
        return prepare(size, settings)

    def clock():
        events.append("clock")
        return next(ticks)

    with patch.object(benchmark, "_prepare", prepare_corpus), patch.object(benchmark, "perf_counter", clock):
        result = benchmark.run_benchmark(config, sizes=[2], repeats=3)
    assert events == ["prepare"] + ["clock"] * 6
    measurement, = result["measurements"]
    assert measurement["seconds_runs"] == [0.5, 0.25, 0.125]
    assert measurement["seconds_median"] == 0.25

def test_identical_source_pairs_are_not_served_from_cache(config: AnalyzerConfig) -> None:
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        result = benchmark.run_benchmark(config, sizes=[19], repeats=2)
    assert compare.call_count == 342
    assert result["measurements"][0]["comparisons_runs"] == [171, 171]

@pytest.mark.parametrize("sizes,repeats", [([], 1), ([0], 1), ([1], 1), ([True], 1), ([2.5], 1), ([2], 0), ([2], True)])
def test_invalid_arguments_are_rejected(config: AnalyzerConfig, sizes, repeats) -> None:
    with pytest.raises(ValueError):
        benchmark.run_benchmark(config, sizes=sizes, repeats=repeats)

def test_cli_saves_benchmark_json(tmp_path: Path) -> None:
    output = tmp_path / "measurement.json"
    assert main(["benchmark", "--sizes", "2", "4", "--repeats", "2", "--config", str(DATA / "lab2_config.json"), "--output", str(output)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["scope"] == "all_unordered_pairs_via_service"
    assert [m["comparisons_runs"] for m in result["measurements"]] == [[1, 1], [6, 6]]

def test_cli_rejects_invalid_size_without_overwriting_output(tmp_path: Path) -> None:
    output = tmp_path / "measurement.json"
    output.write_text("previous result", encoding="utf-8")
    assert main(["benchmark", "--sizes", "1", "--config", str(DATA / "lab2_config.json"), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == "previous result"

def test_cli_cannot_overwrite_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    original = (DATA / "lab2_config.json").read_text(encoding="utf-8")
    config_path.write_text(original, encoding="utf-8")
    assert main(["benchmark", "--config", str(config_path), "--output", str(config_path)]) == 2
    assert config_path.read_text(encoding="utf-8") == original

def test_scaling_counts_single_query_and_records_memory(config: AnalyzerConfig) -> None:
    report = benchmark.run_scaling_benchmark(config, sizes=[3, 5])
    assert report["time_and_memory_separate_runs"] and report["cache"] == "disabled"
    assert [r["eligible_candidates"] for r in report["measurements"]] == [2, 4]
    for measurement in report["measurements"]:
        assert measurement["top_k_equivalent"]
        for strategy, row in measurement["strategies"].items():
            assert row["comparisons_runs"] == row["memory_comparisons_runs"] == [measurement["records"] - 1] * 3
            assert len(row["seconds_runs"]) == len(row["peak_bytes_runs"]) == 3
            assert all(value > 0 for value in row["peak_bytes_runs"])
            assert row["peak_bytes_median"] == sorted(row["peak_bytes_runs"])[1]
            assert bool(row["index_versions"]) == (strategy == "indexed")
    assert not tracemalloc.is_tracing()

def test_scaling_timer_is_not_running_under_tracemalloc(config: AnalyzerConfig) -> None:
    prepare = benchmark._prepare
    prepared = []
    clock_values = iter([0.0, 0.5, 1.0, 1.25, 2.0, 2.25, 3.0, 3.125, 4.0, 4.125, 5.0, 5.0625])
    def clock():
        assert not tracemalloc.is_tracing()
        return next(clock_values)
    def prepare_corpus(size, settings):
        prepared.append(tracemalloc.is_tracing())
        return prepare(size, settings)
    with patch.object(benchmark, "perf_counter", clock), patch.object(benchmark, "_prepare", prepare_corpus):
        report = benchmark.run_scaling_benchmark(config, sizes=[2])
    assert prepared == [False] + [True] * 6
    row = report["measurements"][0]
    assert row["strategies"]["full"]["seconds_runs"] == [0.5, 0.125, 0.125]
    assert row["strategies"]["indexed"]["seconds_runs"] == [0.25, 0.25, 0.0625]
    assert row["strategies"]["full"]["seconds_median"] == 0.125
    assert row["strategies"]["indexed"]["seconds_median"] == 0.25
    assert row["speedup_full_over_indexed"] == 0.5

def test_scaling_memory_tracing_is_stopped_on_failure(config: AnalyzerConfig) -> None:
    original = benchmark.ComparisonService.top_k
    def search(service, *args, **kwargs):
        if tracemalloc.is_tracing():
            raise RuntimeError("memory run failed")
        return original(service, *args, **kwargs)
    with patch.object(benchmark.ComparisonService, "top_k", search):
        with pytest.raises(RuntimeError, match="memory run failed"):
            benchmark.run_scaling_benchmark(config, sizes=[2])
    assert not tracemalloc.is_tracing()

@pytest.mark.parametrize("options", [{"sizes": []}, {"sizes": [1]}, {"sizes": [True]}, {"repeats": 2}, {"seed": True}])
def test_scaling_rejects_invalid_parameters(config: AnalyzerConfig, options) -> None:
    with pytest.raises(ValueError):
        benchmark.run_scaling_benchmark(config, **options)