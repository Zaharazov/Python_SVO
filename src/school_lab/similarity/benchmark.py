import platform
import random
import tracemalloc
from collections.abc import Sequence
from itertools import combinations
from statistics import median
from time import perf_counter
from typing import Literal, TypedDict

from .comparison import ComparisonResult
from .configuration import AnalyzerConfig, AssignmentCatalog
from .models import Submission
from .repositories import InMemorySubmissionRepository
from .service import ComparisonService

class _ScalingRuns(TypedDict):
    seconds_runs: list[float]
    peak_bytes_runs: list[int]
    comparisons_runs: list[int]
    memory_comparisons_runs: list[int]
    index_versions: set[str]

class _NoCache:
    def get(self, key: str) -> ComparisonResult | None:
        return None

    def set(self, key: str, result: ComparisonResult) -> None:
        pass

def _prepare(size: int, config: AnalyzerConfig) -> tuple[ComparisonService, list[str]]:
    assignments = AssignmentCatalog.model_validate({
        "schema_version": 1,
        "assignments": [{
            "assignment_id": "benchmark", "title": "Синтетическая нагрузка",
            "requirements": [], "templates": [],
        }],
    })
    repository = InMemorySubmissionRepository(assignments)
    identifiers = []
    for i in range(size):
        identifier = f"load-{i}"
        repository.add(Submission(
            submission_id=identifier, student_id=f"student-{i}",
            assignment_id="benchmark", family_id="load-only",
            source=f"def solve(x):\n    return x + {i % 17}\n",
        ))
        identifiers.append(identifier)
    service = ComparisonService(
        repository, n=config.shingle_size, evidence_limit=config.evidence_limit,
        implementation_version=config.implementation_version, cache=_NoCache(),
    )
    return service, identifiers

def run_benchmark(
    config: AnalyzerConfig, sizes: Sequence[int] = (10, 30, 100), repeats: int = 3,
) -> dict[str, object]:
    if not sizes or any(type(size) is not int or size < 2 for size in sizes):
        raise ValueError("Размеры корпусов должны быть целыми числами не меньше 2")
    if type(repeats) is not int or repeats < 1:
        raise ValueError("Число повторов должно быть положительным целым числом")
    measurements = []
    for size in sizes:
        service, identifiers = _prepare(size, config)
        durations = []
        counts = []
        for _ in range(repeats):
            comparisons = 0
            started = perf_counter()
            for left, right in combinations(identifiers, 2):
                service.compare(left, right)
                comparisons += 1
            durations.append(perf_counter() - started)
            counts.append(comparisons)
        measurements.append({
            "records": size,
            "expected_comparisons": size * (size - 1) // 2,
            "comparisons_runs": counts,
            "seconds_runs": durations,
            "seconds_median": median(durations),
        })
    return {
        "scope": "all_unordered_pairs_via_service",
        "cache": "disabled",
        "synthetic_load_only": True,
        "generator": "notebook-load-v1: def solve(x): return x + i % 17",
        "excluded_from_timing": ["corpus_generation", "repository_loading", "configuration_loading", "json_output"],
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "analyzer_config": config.model_dump(),
        "repeats": repeats,
        "measurements": measurements,
    }

def run_scaling_benchmark(
    config: AnalyzerConfig, sizes: Sequence[int] = (100, 1000, 5000),
    repeats: int = 3, seed: int = 42,
) -> dict[str, object]:
    if not sizes or any(type(size) is not int or size < 2 for size in sizes):
        raise ValueError("Размеры корпусов должны быть целыми числами не меньше 2")
    if type(repeats) is not int or repeats < 3:
        raise ValueError("Нужны минимум три повтора")
    if type(seed) is not int:
        raise ValueError("Seed должен быть целым числом")
    if tracemalloc.is_tracing():
        raise ValueError("Остановите внешнее трассирование памяти перед замерами времени")
    measurements = []
    for size in sizes:
        service, identifiers = _prepare(size, config)
        query_id = random.Random(seed).choice(identifiers)
        strategies: tuple[Literal["full", "indexed"], ...] = ("full", "indexed")
        runs: dict[str, _ScalingRuns] = {strategy: {"seconds_runs": [], "peak_bytes_runs": [], "comparisons_runs": [],
                           "memory_comparisons_runs": [], "index_versions": set()}
                for strategy in strategies}
        results = {}
        for repeat in range(repeats):
            for strategy in (strategies if repeat % 2 == 0 else strategies[::-1]):
                started = perf_counter()
                result = service.top_k(query_id, k=config.top_k, strategy=strategy)
                elapsed = perf_counter() - started
                runs[strategy]["seconds_runs"].append(elapsed)
                runs[strategy]["comparisons_runs"].append(result.comparisons)
                if result.index_version is not None:
                    runs[strategy]["index_versions"].add(result.index_version)
                results[strategy] = result
            if results["full"].matches != results["indexed"].matches or results["full"].issues != results["indexed"].issues:
                raise ValueError("Результаты full и indexed различаются")
        for strategy in strategies:
            for _ in range(repeats):
                tracemalloc.start()
                try:
                    memory_service, memory_ids = _prepare(size, config)
                    result = memory_service.top_k(query_id, k=config.top_k, strategy=strategy)
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
                if result.matches != results["full"].matches or result.issues != results["full"].issues:
                    raise ValueError("Выдача изменилась в прогоне памяти")
                runs[strategy]["peak_bytes_runs"].append(peak)
                runs[strategy]["memory_comparisons_runs"].append(result.comparisons)
                del memory_service, memory_ids, result
        full_median = median(runs["full"]["seconds_runs"])
        indexed_median = median(runs["indexed"]["seconds_runs"])
        measurements.append({
            "records": size, "query_id": query_id, "eligible_candidates": size - 1,
            "top_k_equivalent": True,
            "strategies": {strategy: {**row, "seconds_median": median(row["seconds_runs"]),
                                      "peak_bytes_median": median(row["peak_bytes_runs"]),
                                      "index_versions": sorted(row["index_versions"])}
                           for strategy, row in runs.items()},
            "speedup_full_over_indexed": full_median / indexed_median if indexed_median else None,
        })
    return {
        "scope": "one_fixed_query_per_corpus; not_all_pairs", "cache": "disabled",
        "time_scope": "service_top_k; corpus_preparation_excluded; indexed_includes_index_build",
        "memory_scope": "fresh_corpus_preparation_and_service_top_k; existing_interpreter_and_config_excluded",
        "memory_metric": "tracemalloc_peak_python_allocated_bytes; not_process_RSS",
        "time_and_memory_separate_runs": True, "synthetic_load_only": True,
        "generator": "notebook-load-v1: def solve(x): return x + i % 17",
        "seed": seed, "seed_usage": "fixed_query_selection; corpus_generation_is_deterministic",
        "repeats": repeats, "analyzer_config": config.model_dump(),
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "measurements": measurements,
    }