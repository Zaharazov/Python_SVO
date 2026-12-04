import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from school_lab.similarity.comparison import compare_sources
from school_lab.similarity.features import InvalidSource, features
from school_lab.similarity.models import Submission
from school_lab.similarity.service import ComparisonService, eligible

class MemoryRepository:
    def __init__(self, submissions: list[Submission]) -> None:
        self.items = {s.submission_id: s for s in submissions}
        self.requested_assignment: str | None = None

    def get(self, submission_id: str) -> Submission | None:
        return self.items.get(submission_id)

    def iter_by_assignment(self, assignment_id: str) -> Iterator[Submission]:
        self.requested_assignment = assignment_id
        return (s for s in self.items.values() if s.assignment_id == assignment_id)

def submission(
    identifier: str, source: str = "x = 1\n", *, student: str | None = None,
    assignment: str = "squares",
) -> Submission:
    return Submission(
        submission_id=identifier, student_id=student or identifier,
        assignment_id=assignment, family_id=f"family-{identifier}", source=source,
    )

@pytest.mark.parametrize(
    "candidate,expected",
    [
        (submission("query"), False),
        (submission("repeat", student="query"), False),
        (submission("other", assignment="other-task"), False),
        (submission("candidate"), True),
    ],
)
def test_eligibility(candidate: Submission, expected: bool) -> None:
    assert eligible(submission("query"), candidate) is expected


def test_filtering_happens_before_comparison() -> None:
    repository = MemoryRepository([
        submission("query"),
        submission("repeat", "def broken(:\n", student="query"),
        submission("other", "def broken(:\n", assignment="other-task"),
        submission("candidate"),
    ])
    result = ComparisonService(repository).top_k("query")
    assert repository.requested_assignment == "squares"
    assert [m.submission_id for m in result.matches] == ["candidate"]
    assert result.matches[0].comparison.score == 1.0
    assert result.matches[0].comparison.evidence
    assert result.comparisons == 1
    assert result.issues == ()

def test_equal_scores_are_sorted_by_id_regardless_of_repository_order() -> None:
    items = [submission("query"), submission("z"), submission("a"), submission("m")]
    forward = ComparisonService(MemoryRepository(items)).top_k("query", k=2)
    backward = ComparisonService(MemoryRepository(list(reversed(items)))).top_k("query", k=2)
    assert forward == backward
    assert [m.submission_id for m in forward.matches] == ["a", "m"]
    assert forward.comparisons == 3

def test_ranking_prefers_score_over_id_and_keeps_zero_scores() -> None:
    result = ComparisonService(MemoryRepository([
        submission("query"), submission("a-zero", "y = 2\n"),
        submission("b-partial", "x = 1\ny = 2\n"), submission("z-exact"),
    ])).top_k("query", k=10)
    assert [m.submission_id for m in result.matches] == ["z-exact", "b-partial", "a-zero"]
    scores = [m.comparison.score for m in result.matches]
    assert scores[0] == 1.0 and scores[-1] == 0.0
    assert scores[1] is not None and 0 < scores[1] < 1

def test_invalid_candidate_is_reported_and_search_continues() -> None:
    result = ComparisonService(MemoryRepository([
        submission("query"), submission("broken", "def broken(:\n"), submission("valid"),
    ])).top_k("query")
    assert [m.submission_id for m in result.matches] == ["valid"]
    assert [(i.submission_id, i.status) for i in result.issues] == [("broken", "invalid_source")]
    assert result.issues[0].message
    assert result.comparisons == 2

def test_empty_union_is_reported_and_excluded_from_ranking() -> None:
    result = ComparisonService(MemoryRepository([
        submission("query", ""), submission("empty", "# comment\n"), submission("nonempty"),
    ])).top_k("query")
    assert [m.submission_id for m in result.matches] == ["nonempty"]
    assert result.matches[0].comparison.score == 0.0
    assert [(i.submission_id, i.status) for i in result.issues] == [("empty", "insufficient_data")]
    assert result.comparisons == 2

def test_template_is_forwarded_to_comparison() -> None:
    template = "from typing import Iterable\n"
    result = ComparisonService(MemoryRepository([
        submission("query", template + "x = 1\n"),
        submission("candidate", template + "y = 2\n"),
    ])).top_k("query", template=template)
    comparison = result.matches[0].comparison
    assert comparison.score == 0.0 and comparison.evidence == ()
    assert comparison.template == template
    assert comparison.left_template_lines == comparison.right_template_lines == (1,)

def test_empty_candidate_set() -> None:
    result = ComparisonService(MemoryRepository([submission("query")])).top_k("query")
    assert result.matches == result.issues == ()
    assert result.comparisons == 0

def test_invalid_query_is_rejected_even_without_candidates() -> None:
    service = ComparisonService(MemoryRepository([submission("query", "def broken(:\n")]))
    with pytest.raises(InvalidSource):
        service.top_k("query")

def test_unknown_query_is_reported() -> None:
    with pytest.raises(KeyError, match="missing"):
        ComparisonService(MemoryRepository([])).top_k("missing")

@pytest.mark.parametrize("k", [0, -1])
def test_invalid_k_is_rejected(k: int) -> None:
    with pytest.raises(ValueError, match="k должен"):
        ComparisonService(MemoryRepository([submission("query")])).top_k("query", k=k)

@pytest.mark.parametrize("options", [{"n": 0}, {"evidence_limit": -1}])
def test_invalid_comparison_options_are_rejected(options: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        ComparisonService(MemoryRepository([]), **options)

def test_comparison_parameters_are_used() -> None:
    left, right = submission("query", "x\n"), submission("candidate", "x\n")
    result = ComparisonService(MemoryRepository([left, right]), n=1, evidence_limit=0).top_k("query")
    assert result.matches[0].comparison == compare_sources(left.source, right.source, n=1, evidence_limit=0)
    assert result.matches[0].comparison.score == 1.0

def test_prepared_corpus_matches_full_enumeration() -> None:
    data = Path(__file__).parent.parent / "data"
    corpus = [Submission.model_validate_json(line) for line in (data / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    assignments = json.loads((data / "lab2_assignments.json").read_text(encoding="utf-8"))
    templates = {
        (a["assignment_id"], t["template_id"], t["version"]): t["source"]
        for a in assignments["assignments"] for t in a["templates"]
    }
    service = ComparisonService(MemoryRepository(corpus))
    for query in corpus:
        template = templates[(query.assignment_id, query.template_id, query.template_version)]
        query_features = features(query.source, template=template)
        reference = []
        comparisons = 0
        for candidate in corpus:
            if (candidate.submission_id == query.submission_id
                    or candidate.assignment_id != query.assignment_id
                    or candidate.student_id == query.student_id):
                continue
            comparisons += 1
            candidate_features = features(candidate.source, template=template)
            union = query_features | candidate_features
            if union:
                reference.append((candidate.submission_id, len(query_features & candidate_features) / len(union)))
        reference.sort(key=lambda item: (-item[1], item[0]))
        result = service.top_k(query.submission_id, template=template)
        assert [(m.submission_id, m.comparison.score) for m in result.matches] == reference[:3]
        assert result.comparisons == comparisons
        assert result.issues == ()