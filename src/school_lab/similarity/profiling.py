import cProfile
import platform
import pstats
from dataclasses import asdict
from pathlib import Path
from typing import Literal, Protocol, TypedDict, cast

from ..hashing import stable_hash
from .benchmark import _NoCache
from .configuration import AnalyzerConfig, AssignmentCatalog
from .features import InvalidSource, source_tokens
from .models import Submission
from .repositories import InMemorySubmissionRepository
from .service import ComparisonService
from .sources import SubmissionSource

class _ProfileStats(Protocol):
    stats: dict[tuple[str, int, str], tuple[int, int, float, float, object]]
    total_calls: int
    prim_calls: int
    total_tt: float

class _FunctionProfile(TypedDict):
    file: str
    line: int
    function: str
    primitive_calls: int
    calls: int
    self_seconds: float
    cumulative_seconds: float

def run_profiling(
    corpus_path: Path, assignments: AssignmentCatalog, config: AnalyzerConfig,
    query_ids: list[str] | None = None, limit: int = 20,
) -> dict[str, object]:
    if type(limit) is not int or limit < 1:
        raise ValueError("Лимит функций должен быть положительным целым числом")
    repository = InMemorySubmissionRepository(assignments)
    corpus, invalid_sources = {}, {}
    with SubmissionSource(corpus_path).open() as records:
        for record in records:
            if record.error is not None or record.submission is None:
                raise ValueError(f"Ошибка корпуса в строке {record.line_no}: {record.error}")
            submission = record.submission
            if submission.submission_id in corpus:
                raise ValueError("Повтор submission_id в корпусе")
            repository.add(submission)
            corpus[submission.submission_id] = submission
            try:
                source_tokens(submission.source)
            except InvalidSource as exc:
                invalid_sources[submission.submission_id] = str(exc)
    queries = sorted(corpus.keys() - invalid_sources.keys()) if query_ids is None else list(query_ids)
    if not queries or len(set(queries)) != len(queries) or any(q not in corpus or q in invalid_sources for q in queries):
        raise ValueError("Нужны уникальные существующие запросы с корректным Python")

    def template_for(submission: Submission) -> str:
        template = assignments.get_template(submission.assignment_id, submission.template_id, submission.template_version)
        return template.source if template is not None else ""

    profiles, results = {}, {}
    project_root = Path(__file__).resolve().parent.parent
    strategies: tuple[Literal["full", "indexed"], ...] = ("full", "indexed")
    for strategy in strategies:
        service = ComparisonService(
            repository, n=config.shingle_size, evidence_limit=config.evidence_limit,
            implementation_version=config.implementation_version,
            template_resolver=template_for, cache=_NoCache(),
        )
        profiler = cProfile.Profile()
        with profiler:
            batch = [service.top_k(query, k=config.top_k, strategy=strategy) for query in queries]
        results[strategy] = batch
        stats = cast(_ProfileStats, pstats.Stats(profiler))
        functions: list[_FunctionProfile] = [
            {"file": filename, "line": line, "function": name,
             "primitive_calls": primitive, "calls": calls,
             "self_seconds": own, "cumulative_seconds": cumulative}
            for (filename, line, name), (primitive, calls, own, cumulative, _) in stats.stats.items()
        ]
        cumulative = sorted(functions, key=lambda row: (-row["cumulative_seconds"], row["file"], row["line"], row["function"]))
        own = sorted(functions, key=lambda row: (-row["self_seconds"], row["file"], row["line"], row["function"]))
        profiles[strategy] = {
            "total_calls": stats.total_calls, "primitive_calls": stats.prim_calls,
            "profile_total_seconds": stats.total_tt,
            "top_by_cumulative": cumulative[:limit], "top_by_self": own[:limit],
            "project_functions": [row for row in cumulative if Path(row["file"]).is_relative_to(project_root)],
            "comparisons": sum(r.comparisons for r in batch),
            "query_results": [asdict(r) for r in batch],
        }
    for full, indexed in zip(results["full"], results["indexed"]):
        if full.matches != indexed.matches or full.issues != indexed.issues:
            raise ValueError("Профилируемые стратегии дали разные результаты")
    return {
        "schema_version": 1, "profiler": "cProfile", "cache": "disabled",
        "scope": "service_top_k_batch; indexed_includes_per_query_index_build",
        "timing_note": "Profiler overhead is included. These timings are not ordinary benchmark wall times. Cumulative times overlap and must not be summed.",
        "excluded_from_profile": ["file_loading", "repository_loading", "query_validation", "json_output"],
        "corpus_hash": stable_hash({key: value.model_dump() for key, value in corpus.items()}),
        "records": len(corpus), "query_ids": queries, "invalid_sources": invalid_sources,
        "analyzer_config": config.model_dump(), "assignments": assignments.model_dump(mode="json"),
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "limit": limit, "profiles": profiles, "top_k_equivalent": True,
    }