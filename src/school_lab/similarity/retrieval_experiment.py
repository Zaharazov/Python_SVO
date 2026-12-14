import platform
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Literal, TypedDict

from ..hashing import stable_hash
from .benchmark import _NoCache
from .configuration import AnalyzerConfig, AssignmentCatalog
from .features import InvalidSource, features
from .index import TokenIndex
from .models import Submission
from .repositories import InMemorySubmissionRepository
from .service import ComparisonService, eligible
from .sources import SubmissionSource

class _PreparedRun(TypedDict):
    features_seconds: float
    index_build_seconds: float
    lookup_filter_seconds: float
    index_version: str

class _RecallRow(TypedDict):
    query_id: str
    reference_ids: list[str]
    candidate_ids: list[str]
    retained_count: int
    reference_count: int
    lost_ids: list[str]
    recall: float | None

def run_retrieval_experiment(
    corpus_path: Path, assignments: AssignmentCatalog, config: AnalyzerConfig,
    query_ids: list[str] | None = None, repeats: int = 3,
) -> dict[str, object]:
    if type(repeats) is not int or repeats < 3:
        raise ValueError("Для эксперимента нужны минимум три повтора")
    repository = InMemorySubmissionRepository(assignments)
    corpus = {}
    with SubmissionSource(corpus_path).open() as records:
        for record in records:
            if record.error is not None or record.submission is None:
                raise ValueError(f"Ошибка корпуса в строке {record.line_no}: {record.error}")
            submission = record.submission
            if submission.submission_id in corpus:
                raise ValueError("Повтор submission_id в корпусе")
            repository.add(submission)
            corpus[submission.submission_id] = submission

    def template_for(submission: Submission) -> str:
        template = assignments.get_template(submission.assignment_id, submission.template_id, submission.template_version)
        return template.source if template is not None else ""

    templates = {identifier: template_for(s) for identifier, s in corpus.items()}
    corpus_hash = stable_hash({key: value.model_dump() for key, value in corpus.items()})
    index_config: dict[str, object] = {"analyzer": config.model_dump(), "templates": templates}
    prepared_runs: list[_PreparedRun] = []
    selected = {}
    for _ in range(repeats):
        started = perf_counter()
        values, invalid_sources = {}, {}
        for identifier, submission in corpus.items():
            try:
                values[identifier] = features(submission.source, template=templates[identifier], n=config.shingle_size)
            except InvalidSource as exc:
                invalid_sources[identifier] = str(exc)
        features_finished = perf_counter()
        index = TokenIndex(values, config=index_config, corpus_hash=corpus_hash)
        index_finished = perf_counter()
        if query_ids is None:
            queries = sorted(values)
        else:
            queries = list(query_ids)
        if not queries or len(set(queries)) != len(queries) or any(q not in values for q in queries):
            raise ValueError("Нужны уникальные существующие запросы с корректным Python")
        lookup_started = perf_counter()
        selected = {
            query: sorted(identifier for identifier in index.candidate_ids(query)
                          if eligible(corpus[query], corpus[identifier]))
            for query in queries
        }
        lookup_finished = perf_counter()
        prepared_runs.append({
            "features_seconds": features_finished - started,
            "index_build_seconds": index_finished - features_finished,
            "lookup_filter_seconds": lookup_finished - lookup_started,
            "index_version": index.version,
        })

    def service() -> ComparisonService:
        return ComparisonService(
            repository, n=config.shingle_size, evidence_limit=config.evidence_limit,
            implementation_version=config.implementation_version, template_resolver=template_for,
            cache=_NoCache(),
        )

    durations: dict[str, list[float]] = {"full": [], "indexed": []}
    comparison_runs: dict[str, list[int]] = {"full": [], "indexed": []}
    strategies: tuple[Literal["full", "indexed"], ...] = ("full", "indexed")
    index_versions = {}
    for repeat in range(repeats):
        batches = {}
        for strategy in (strategies if repeat % 2 == 0 else strategies[::-1]):
            search = service()
            started = perf_counter()
            batch = [search.top_k(query, k=config.top_k, strategy=strategy) for query in queries]
            elapsed = perf_counter() - started
            durations[strategy].append(elapsed)
            comparison_runs[strategy].append(sum(r.comparisons for r in batch))
            batches[strategy] = batch
        for full, indexed in zip(batches["full"], batches["indexed"]):
            if full.matches != indexed.matches or full.issues != indexed.issues:
                raise ValueError("Результаты full и indexed различаются")
            index_versions[indexed.query_id] = indexed.index_version
    reference_service = service()
    recall_rows: list[_RecallRow] = []
    for query in queries:
        full = reference_service.top_k(query, k=max(1, len(corpus)))
        reference = {m.submission_id for m in full.matches if m.comparison.score is not None and m.comparison.score > 0}
        candidates = set(selected[query])
        retained = reference & candidates
        recall_rows.append({
            "query_id": query, "reference_ids": sorted(reference), "candidate_ids": sorted(candidates),
            "retained_count": len(retained), "reference_count": len(reference),
            "lost_ids": sorted(reference - candidates),
            "recall": len(retained) / len(reference) if reference else None,
        })
    references = sum(r["reference_count"] for r in recall_rows)
    retained_total = sum(r["retained_count"] for r in recall_rows)
    full_median, indexed_median = median(durations["full"]), median(durations["indexed"])
    return {
        "schema_version": 1,
        "corpus_hash": corpus_hash, "records": len(corpus), "query_ids": queries,
        "analyzer_config": config.model_dump(), "assignments": assignments.model_dump(mode="json"),
        "repeats": repeats, "cache": "disabled",
        "randomness": "none; fixed corpus and query order",
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "timing_scope": "batch_of_service_top_k_queries; indexed_rebuilds_per_query",
        "excluded_from_service_timing": ["file_loading", "repository_loading", "recall_calculation", "json_output"],
        "service": {
            strategy: {"seconds_runs": durations[strategy], "seconds_median": median(durations[strategy]),
                       "comparisons_runs": comparison_runs[strategy]}
            for strategy in ("full", "indexed")
        },
        "speedup_full_over_indexed": full_median / indexed_median if indexed_median else None,
        "top_k_equivalent": True,
        "index_versions_by_query": index_versions,
        "prepared_index": {
            "scope": "separate_diagnostic; one_index_for_entire_corpus; not_a_breakdown_of_service_timing",
            "runs": prepared_runs,
            "medians": {key: median(r[key] for r in prepared_runs)
                        for key in ("features_seconds", "index_build_seconds", "lookup_filter_seconds")},
        },
        "candidate_reference": "eligible_full_scan_candidates_with_score_strictly_greater_than_zero",
        "candidate_recall": retained_total / references if references else None,
        "candidate_recall_rows": recall_rows,
        "invalid_sources": invalid_sources,
    }