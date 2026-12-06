import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from school_lab.similarity.cache import InMemoryComparisonCache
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

def test_repeated_search_reuses_pair_result_but_applies_current_k() -> None:
    service = ComparisonService(MemoryRepository([
        submission("query"), submission("a"), submission("b", "y = 2\n"),
    ]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        first = service.top_k("query", k=1)
        assert compare.call_count == 2
        second = service.top_k("query", k=2)
        assert compare.call_count == 2
    assert first.matches == second.matches[:1]
    assert len(second.matches) == 2
    assert first.comparisons == second.comparisons == 2

@pytest.mark.parametrize("changed_id", ["query", "candidate"])
def test_changed_content_with_same_id_is_recomputed(changed_id: str) -> None:
    repository = MemoryRepository([submission("query"), submission("candidate")])
    service = ComparisonService(repository)
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        assert service.top_k("query").matches[0].comparison.score == 1.0
        repository.items[changed_id] = submission(changed_id, "y = 2\n")
        result = service.top_k("query")
        assert compare.call_count == 2
        assert result.matches[0].comparison.score == 0.0

@pytest.mark.parametrize("options", [{"n": 1}, {"evidence_limit": 0}, {"implementation_version": "2"}])
def test_shared_cache_respects_analyzer_options(options: dict[str, object]) -> None:
    repository = MemoryRepository([submission("query"), submission("candidate")])
    cache = InMemoryComparisonCache()
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        ComparisonService(repository, cache=cache).top_k("query")
        changed = ComparisonService(repository, cache=cache, **options)
        result = changed.top_k("query")
        assert compare.call_count == 2
        assert changed.top_k("query") == result
        assert compare.call_count == 2

def test_changing_template_recomputes_result() -> None:
    template = "from typing import Iterable\n"
    service = ComparisonService(MemoryRepository([
        submission("query", template + "x = 1\n"),
        submission("candidate", template + "y = 2\n"),
    ]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        first = service.top_k("query")
        second = service.top_k("query", template=template)
        assert compare.call_count == 2
    assert first.matches[0].comparison.score > 0
    assert second.matches[0].comparison.score == 0.0

def test_reverse_query_preserves_evidence_direction() -> None:
    service = ComparisonService(MemoryRepository([
        submission("left", "x = 1\n"), submission("right", "# comment\nx = 1\n"),
    ]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        forward = service.top_k("left").matches[0].comparison
        backward = service.top_k("right").matches[0].comparison
        assert compare.call_count == 2
        assert service.top_k("left").matches[0].comparison == forward
        assert service.top_k("right").matches[0].comparison == backward
        assert compare.call_count == 2
    assert forward.evidence[0].left_lines == backward.evidence[0].right_lines == (1, 1)
    assert forward.evidence[0].right_lines == backward.evidence[0].left_lines == (2, 2)

def test_insufficient_data_result_is_cached() -> None:
    service = ComparisonService(MemoryRepository([submission("query", ""), submission("empty", "")]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        first = service.top_k("query")
        assert service.top_k("query") == first
        assert compare.call_count == 1
    assert first.issues[0].status == "insufficient_data"

def test_added_candidate_and_changed_student_are_not_hidden_by_cache() -> None:
    repository = MemoryRepository([submission("query"), submission("candidate")])
    service = ComparisonService(repository)
    service.top_k("query")
    repository.items["candidate"] = submission("candidate", student="query")
    repository.items["new"] = submission("new")
    result = service.top_k("query")
    assert [match.submission_id for match in result.matches] == ["new"]
    assert result.comparisons == 1

def test_comment_change_refreshes_evidence_even_when_score_is_unchanged() -> None:
    repository = MemoryRepository([submission("query"), submission("candidate")])
    service = ComparisonService(repository)
    first = service.top_k("query").matches[0].comparison
    repository.items["candidate"] = submission("candidate", "# comment\nx = 1\n")
    second = service.top_k("query").matches[0].comparison
    assert first.score == second.score == 1.0
    assert first.evidence[0].right_lines == (1, 1)
    assert second.evidence[0].right_lines == (2, 2)

def test_public_compare_uses_cache_and_domain_filters() -> None:
    service = ComparisonService(MemoryRepository([
        submission("query"), submission("candidate"), submission("repeat", student="query"),
        submission("other", assignment="other-task"),
    ]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        result = service.compare("query", "candidate")
        assert service.compare("query", "candidate") == result
        assert compare.call_count == 1
    assert result.score == 1.0
    for identifier in ("query", "repeat", "other"):
        with pytest.raises(ValueError):
            service.compare("query", identifier)
    with pytest.raises(KeyError):
        service.compare("query", "missing")

def test_per_submission_templates_are_used_by_compare_top_k_and_cache() -> None:
    repository = MemoryRepository([
        submission("query", "import math\nx = 1\n"),
        submission("candidate", "import sys\nx = 1\n"),
    ])
    templates = {"query": "import math\n", "candidate": "import sys\n"}
    service = ComparisonService(repository, template_resolver=lambda s: templates[s.submission_id])
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        result = service.compare("query", "candidate")
        assert result.score == 1.0
        assert service.top_k("query").matches[0].comparison == result
        assert compare.call_count == 1
        templates["candidate"] = ""
        changed = service.compare("query", "candidate")
        assert compare.call_count == 2
        assert changed.score < 1.0

@pytest.mark.parametrize("query_source", ["x=1\n", "", "x\n"])
@pytest.mark.parametrize("k", [1, 3, 10])
def test_indexed_search_preserves_matches_and_issues(query_source: str, k: int) -> None:
    repository = MemoryRepository([
        submission("query", query_source), submission("copy", "x=1\n"),
        submission("zero-a", "y=2\n"), submission("zero-b", "z=3\n"),
        submission("empty", ""), submission("broken", "def broken(:\n"),
        submission("repeat", "def broken(:\n", student="query"),
        submission("other", "def broken(:\n", assignment="other-task"),
    ])
    service = ComparisonService(repository)
    full = service.top_k("query", k=k)
    indexed = service.top_k("query", k=k, strategy="indexed")
    assert indexed.matches == full.matches
    assert indexed.issues == full.issues
    assert indexed.index_version and full.index_version is None
    assert indexed.comparisons <= full.comparisons

def test_indexed_search_scores_only_positive_candidates() -> None:
    service = ComparisonService(MemoryRepository([
        submission("query"), submission("copy"), submission("zero-a", "y=2\n"),
        submission("zero-b", "z=3\n"),
    ]))
    with patch("school_lab.similarity.service.compare_sources", wraps=compare_sources) as compare:
        result = service.top_k("query", k=3, strategy="indexed")
        assert compare.call_count == result.comparisons == 1
    assert [m.submission_id for m in result.matches] == ["copy", "zero-a", "zero-b"]
    assert [m.comparison.score for m in result.matches] == [1.0, 0.0, 0.0]

def test_indexed_search_respects_each_submission_template() -> None:
    templates = {"query": "import math\n", "candidate": "import sys\n", "zero": "import sys\n"}
    service = ComparisonService(MemoryRepository([
        submission("query", "import math\nx=1\n"),
        submission("candidate", "import sys\nx=1\n"),
        submission("zero", "import sys\ny=2\n"),
    ]), template_resolver=lambda s: templates[s.submission_id])
    full = service.top_k("query")
    indexed = service.top_k("query", strategy="indexed")
    assert indexed.matches == full.matches
    assert indexed.matches[-1].comparison.right_template_lines == (1,)

def test_index_version_is_stable_across_repository_order() -> None:
    items = [submission("query"), submission("b"), submission("a", "y=2\n")]
    forward = ComparisonService(MemoryRepository(items)).top_k("query", strategy="indexed")
    backward = ComparisonService(MemoryRepository(list(reversed(items)))).top_k("query", strategy="indexed")
    assert forward == backward

def test_indexed_search_with_no_candidates() -> None:
    result = ComparisonService(MemoryRepository([submission("query")])).top_k("query", strategy="indexed")
    assert result.matches == result.issues == ()
    assert result.comparisons == 0 and result.index_version

def test_indexed_search_rejects_invalid_query() -> None:
    service = ComparisonService(MemoryRepository([submission("query", "def broken(:\n")]))
    with pytest.raises(InvalidSource):
        service.top_k("query", strategy="indexed")

def test_unknown_search_strategy_is_rejected() -> None:
    with pytest.raises(ValueError, match="стратегия"):
        ComparisonService(MemoryRepository([submission("query")])).top_k("query", strategy="unknown")

def test_prepared_corpus_indexed_and_full_search_are_equivalent() -> None:
    data = Path(__file__).parent.parent / "data"
    corpus = [Submission.model_validate_json(line) for line in (data / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    service = ComparisonService(MemoryRepository(corpus))
    for query in corpus:
        full = service.top_k(query.submission_id, k=50, template="from typing import Iterable\n")
        indexed = service.top_k(query.submission_id, k=50, template="from typing import Iterable\n", strategy="indexed")
        assert indexed.matches == full.matches
        assert indexed.issues == full.issues
        assert indexed.comparisons <= full.comparisons