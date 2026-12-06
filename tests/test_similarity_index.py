import json
from pathlib import Path

import pytest

from school_lab.hashing import stable_hash
from school_lab.similarity.comparison import jaccard
from school_lab.similarity.features import features
from school_lab.similarity.index import TokenIndex

CONFIG = {"method": "token-jaccard", "n": 3, "template": ""}

def build(sources: dict[str, str]) -> TokenIndex:
    return TokenIndex(
        {identifier: features(source) for identifier, source in sources.items()},
        config=CONFIG, corpus_hash=stable_hash(sources),
    )

def test_common_features_select_candidates_and_exclude_query() -> None:
    index = build({"query": "x = 1\n", "copy": "x=1\n", "partial": "x=1\ny=2\n", "different": "z=3\n"})
    assert index.candidate_ids("query") == frozenset({"copy", "partial"})

def test_candidates_are_deduplicated_across_shared_features() -> None:
    index = build({"query": "a = b + c\n", "copy": "a=b+c\n"})
    assert index.candidate_ids("query") == frozenset({"copy"})

@pytest.mark.parametrize("source", ["", "# comment\n", "x\n"])
def test_empty_query_features_produce_no_candidates(source: str) -> None:
    index = build({"query": source, "candidate": "x=1\n"})
    assert index.candidate_ids("query") == frozenset()

def test_no_shared_features_or_other_documents() -> None:
    assert build({"query": "x=1\n", "different": "y=2\n"}).candidate_ids("query") == frozenset()
    assert build({"query": "x=1\n"}).candidate_ids("query") == frozenset()

def test_unknown_query_is_not_treated_as_known_empty_query() -> None:
    with pytest.raises(KeyError):
        build({"empty": ""}).candidate_ids("missing")
    with pytest.raises(KeyError):
        build({}).candidate_ids("missing")

def test_prepared_features_are_copied_at_construction() -> None:
    query = set(features("x=1\n"))
    supplied = {"query": query, "copy": set(query)}
    index = TokenIndex(supplied, config=CONFIG, corpus_hash="corpus-1")
    version = index.version
    query.clear()
    supplied.clear()
    assert index.candidate_ids("query") == frozenset({"copy"})
    assert index.version == version

def test_version_is_independent_of_document_and_feature_order() -> None:
    sources = {"a": "x=1\ny=2\n", "b": "x=1\n"}
    first = build(sources)
    reverse = TokenIndex(
        {identifier: set(features(source)) for identifier, source in reversed(list(sources.items()))},
        config=dict(reversed(list(CONFIG.items()))), corpus_hash=stable_hash(sources),
    )
    assert first.version == reverse.version
    assert first.config_hash == reverse.config_hash
    assert first.corpus_hash == reverse.corpus_hash

@pytest.mark.parametrize("changes", [{"n": 4}, {"template": "import sys\n"}, {"implementation_version": "2"}])
def test_version_includes_analyzer_configuration(changes: dict[str, object]) -> None:
    values = {"a": features("x=1\n")}
    first = TokenIndex(values, config=CONFIG, corpus_hash="corpus-1")
    changed = TokenIndex(values, config={**CONFIG, **changes}, corpus_hash="corpus-1")
    assert first.version != changed.version

def test_version_includes_corpus_even_when_features_are_unchanged() -> None:
    first = build({"a": "x=1\n"})
    changed = build({"a": "# new line\nx=1\n"})
    assert first.config_hash == changed.config_hash
    assert first.corpus_hash != changed.corpus_hash
    assert first.version != changed.version

def test_version_includes_feature_contents_and_document_ids() -> None:
    original = TokenIndex({"a": features("x=1\n")}, config=CONFIG, corpus_hash="corpus-1")
    changed = TokenIndex({"a": features("y=2\n")}, config=CONFIG, corpus_hash="corpus-1")
    renamed = TokenIndex({"b": features("x=1\n")}, config=CONFIG, corpus_hash="corpus-1")
    assert len({original.version, changed.version, renamed.version}) == 3

def test_returned_candidates_cannot_modify_index() -> None:
    index = build({"a": "x=1\n", "b": "x=1\n"})
    candidates = set(index.candidate_ids("a"))
    candidates.clear()
    assert index.candidate_ids("a") == frozenset({"b"})

def test_prepared_corpus_retains_exactly_all_positive_score_candidates() -> None:
    data = Path(__file__).parent.parent / "data"
    rows = [json.loads(line) for line in (data / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    assignments = json.loads((data / "lab2_assignments.json").read_text(encoding="utf-8"))
    templates = {
        (a["assignment_id"], t["template_id"], t["version"]): t["source"]
        for a in assignments["assignments"] for t in a["templates"]
    }
    values = {
        row["submission_id"]: features(row["source"], template=templates[(row["assignment_id"], row["template_id"], row["template_version"])])
        for row in rows
    }
    index = TokenIndex(values, config={**CONFIG, "templates": assignments}, corpus_hash=stable_hash(rows))
    for query_id, query_features in values.items():
        expected = {
            identifier for identifier, candidate_features in values.items()
            if identifier != query_id and (jaccard(query_features, candidate_features) or 0) > 0
        }
        assert index.candidate_ids(query_id) == frozenset(expected)
    assert "tuning-0-4" in index.candidate_ids("tuning-0-0")