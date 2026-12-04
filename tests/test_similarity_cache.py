import pytest

from school_lab.similarity.cache import InMemoryComparisonCache, pair_comparison_key
from school_lab.similarity.comparison import compare_sources

def test_configuration_key_order_does_not_change_key() -> None:
    assert pair_comparison_key("a", "b", {"n": 3, "version": "1"}) == pair_comparison_key("a", "b", {"version": "1", "n": 3})

@pytest.mark.parametrize("left,right", [("changed", "b"), ("a", "changed"), ("b", "a")])
def test_changing_either_source_or_direction_changes_key(left: str, right: str) -> None:
    assert pair_comparison_key(left, right, {}) != pair_comparison_key("a", "b", {})

@pytest.mark.parametrize("field,value", [("n", 4), ("template", "import sys\n"), ("implementation_version", "2"), ("evidence_limit", 0), ("method", "other"), ("template_policy", "other")])
def test_changing_analyzer_configuration_changes_key(field: str, value: object) -> None:
    config = {"n": 3, "template": "", "implementation_version": "1", "evidence_limit": 3, "method": "token-jaccard", "template_policy": "exact-line-windows-v1"}
    assert pair_comparison_key("a", "b", config) != pair_comparison_key("a", "b", {**config, field: value})

@pytest.mark.parametrize("source", ["x = 1\n", ""])
def test_cache_preserves_result_including_insufficient_data(source: str) -> None:
    cache = InMemoryComparisonCache()
    result = compare_sources(source, source)
    assert cache.get("missing") is None
    cache.set("pair", result)
    assert cache.get("pair") is result
    assert InMemoryComparisonCache().get("pair") is None