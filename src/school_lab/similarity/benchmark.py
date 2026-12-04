import platform
from collections.abc import Sequence
from itertools import combinations
from statistics import median
from time import perf_counter

from .comparison import ComparisonResult
from .configuration import AnalyzerConfig, AssignmentCatalog
from .models import Submission
from .repositories import InMemorySubmissionRepository
from .service import ComparisonService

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