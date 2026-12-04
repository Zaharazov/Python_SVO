from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, Protocol

from .cache import ComparisonCache, InMemoryComparisonCache, pair_comparison_key
from .comparison import ComparisonResult, compare_sources
from .features import InvalidSource, source_tokens
from .models import Submission

class SubmissionRepository(Protocol):
    def get(self, submission_id: str) -> Submission | None: ...

    def iter_by_assignment(self, assignment_id: str) -> Iterator[Submission]: ...

@dataclass(frozen=True, slots=True)
class CandidateMatch:
    submission_id: str
    comparison: ComparisonResult

@dataclass(frozen=True, slots=True)
class CandidateIssue:
    submission_id: str
    status: Literal["invalid_source", "insufficient_data"]
    message: str

@dataclass(frozen=True, slots=True)
class TopKResult:
    query_id: str
    matches: tuple[CandidateMatch, ...]
    issues: tuple[CandidateIssue, ...]
    comparisons: int

def eligible(a: Submission, b: Submission) -> bool:
    return (
        a.submission_id != b.submission_id
        and a.assignment_id == b.assignment_id
        and a.student_id != b.student_id
    )

class ComparisonService:
    def __init__(
        self, repository: SubmissionRepository, n: int = 3, evidence_limit: int = 3,
        *, cache: ComparisonCache | None = None, implementation_version: str = "1",
    ) -> None:
        if n < 1:
            raise ValueError("n должен быть положительным")
        if evidence_limit < 0:
            raise ValueError("evidence_limit должен быть неотрицательным")
        self.repository = repository
        self.n = n
        self.evidence_limit = evidence_limit
        self.cache = cache if cache is not None else InMemoryComparisonCache()
        self.implementation_version = implementation_version

    def _compare(self, left: str, right: str, template: str) -> ComparisonResult:
        config: dict[str, object] = {
            "method": "token-jaccard",
            "implementation_version": self.implementation_version,
            "n": self.n,
            "evidence_limit": self.evidence_limit,
            "template_policy": "exact-line-windows-v1",
            "template": template,
        }
        key = pair_comparison_key(left, right, config)
        result = self.cache.get(key)
        if result is None:
            result = compare_sources(
                left, right, template=template, n=self.n, evidence_limit=self.evidence_limit,
            )
            self.cache.set(key, result)
        return result

    def top_k(self, submission_id: str, k: int = 3, *, template: str = "") -> TopKResult:
        if k < 1:
            raise ValueError("k должен быть положительным")
        query = self.repository.get(submission_id)
        if query is None:
            raise KeyError(f"Сдача не найдена: {submission_id}")
        source_tokens(query.source)
        ranked = []
        issues = []
        comparisons = 0
        for candidate in self.repository.iter_by_assignment(query.assignment_id):
            if not eligible(query, candidate):
                continue
            comparisons += 1
            try:
                result = self._compare(query.source, candidate.source, template)
            except InvalidSource as exc:
                issues.append(CandidateIssue(candidate.submission_id, "invalid_source", str(exc)))
                continue
            if result.score is None:
                issues.append(CandidateIssue(
                    candidate.submission_id, "insufficient_data", "Пустое объединение признаков",
                ))
            else:
                ranked.append(CandidateMatch(candidate.submission_id, result))
        ranked.sort(key=lambda hit: (-(hit.comparison.score or 0.0), hit.submission_id))
        return TopKResult(
            query.submission_id, tuple(ranked[:k]),
            tuple(sorted(issues, key=lambda issue: issue.submission_id)), comparisons,
        )