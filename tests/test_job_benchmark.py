import asyncio

import pytest

from school_lab.jobs.benchmark import run_benchmark
from school_lab.jobs import benchmark
from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure

def test_benchmark_compares_fixed_corpus_and_exports_raw_measurements() -> None:
    result = asyncio.run(run_benchmark(jobs=4, repeats=3, source_lines=3, delay_seconds=0))
    assert result["parameters"]["concurrency_limit"] == 3
    assert result["parameters"]["queue_limit"] == 4
    assert result["corpus_hash"] and result["environment"]["python"]
    assert {w["workload"] for w in result["workloads"]} == {"cpu", "delayed"}
    for workload in result["workloads"]:
        assert workload["outcomes_equivalent"]
        hashes = set()
        for mode, data in workload["modes"].items():
            assert data["concurrency_limit"] == (1 if mode == "sequential" else 3)
            assert len(data["runs"]) == 3
            assert data["seconds_median"] > 0 and data["throughput_median"] > 0
            for run in data["runs"]:
                assert sum(run["statuses"].values()) == 4
                assert run["statuses"]["succeeded"] == 4 and run["errors"] == 0
                assert run["throughput_jobs_per_second"] == pytest.approx(4 / run["seconds"])
                hashes.add(run["outcome_hash"])
        assert len(hashes) == 1

def test_benchmark_corpus_hash_is_stable() -> None:
    async def scenario() -> None:
        args = {"jobs": 1, "source_lines": 1, "delay_seconds": 0}
        first = await run_benchmark(**args)
        second = await run_benchmark(**args)
        assert first["corpus_hash"] == second["corpus_hash"]

    asyncio.run(scenario())

def test_benchmark_counts_errors_and_keeps_other_results(monkeypatch: pytest.MonkeyPatch) -> None:
    def analyze(self, submission, context):
        if submission.submission_id == "load-0":
            raise AnalysisFailure("Контрольная ошибка")
        return LengthAnalyzer.analyze(self, submission, context)

    monkeypatch.setattr(benchmark._DelayedLengthAnalyzer, "analyze", analyze)
    result = asyncio.run(run_benchmark(jobs=4, source_lines=3, delay_seconds=0))
    delayed = next(w for w in result["workloads"] if w["workload"] == "delayed")
    assert delayed["outcomes_equivalent"]
    for mode in delayed["modes"].values():
        for run in mode["runs"]:
            assert run["errors"] == run["statuses"]["failed"] == 1
            assert run["statuses"]["succeeded"] == 3
            assert run["throughput_jobs_per_second"] == pytest.approx(4 / run["seconds"])

@pytest.mark.parametrize("options", [
    {"jobs": 0}, {"jobs": True}, {"concurrency_limit": 1}, {"repeats": 2},
    {"source_lines": 0}, {"delay_seconds": -1}, {"delay_seconds": float("nan")},
    {"job_timeout": 0}, {"job_timeout": float("inf")},
])
def test_benchmark_rejects_invalid_parameters(options: dict) -> None:
    with pytest.raises(ValueError):
        asyncio.run(run_benchmark(**options))