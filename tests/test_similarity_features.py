import json
from pathlib import Path

import pytest

from school_lab.similarity.features import (
    InvalidSource, features, ngram_occurrences, occurrences, source_tokens,
    template_lines,
)

TEMPLATE = "from typing import Iterable\n"

def test_comments_and_formatting_do_not_change_features() -> None:
    original = "def solve(values):\n    return sum(values)\n"
    formatted = "# comment\ndef solve( values ):\n  return sum(\n    values\n  ) # end\n"
    assert features(original) == features(formatted)
    assert features(original)

def test_renaming_changes_token_features() -> None:
    original = "def solve(values):\n    return sum(values)\n"
    renamed = "def solve(items):\n    return sum(items)\n"
    assert features(original) != features(renamed)

def test_token_types_distinguish_string_from_number() -> None:
    assert features('x = "1"\n') == frozenset({(
        ("NAME", "x"), ("OP", "="), ("STRING", '"1"'),
    )})
    assert features('x = "1"\n') != features("x = 1\n")

@pytest.mark.parametrize("source", ["", " \n\t\n", "# comment\n", TEMPLATE])
def test_empty_or_template_only_source_has_no_features(source: str) -> None:
    assert features(source, template=TEMPLATE) == frozenset()

@pytest.mark.parametrize(
    "source",
    ["def broken(:\n", "x = (\n", "x = 'unterminated\n", "if True:\nreturn 1\n", "x = 1\x00\n"],
)
def test_invalid_python_produces_explicit_error(source: str) -> None:
    with pytest.raises(InvalidSource, match="Некорректный Python"):
        features(source)

def test_source_is_not_executed() -> None:
    assert features("raise RuntimeError('must not execute')\n")

def test_windows_are_overlapping_triples() -> None:
    tokens = source_tokens("a = b + c\n")
    result = ngram_occurrences(tokens)
    assert [o.feature for o in result] == [
        (("NAME", "a"), ("OP", "="), ("NAME", "b")),
        (("OP", "="), ("NAME", "b"), ("OP", "+")),
        (("NAME", "b"), ("OP", "+"), ("NAME", "c")),
    ]
    assert ngram_occurrences(tokens[:2]) == []

@pytest.mark.parametrize("n", [0, -1])
def test_nonpositive_window_size_is_rejected(n: int) -> None:
    with pytest.raises(ValueError, match="n должен быть положительным"):
        features("", n=n)

def test_features_are_a_set_but_occurrences_preserve_repetitions() -> None:
    source = "x = 1\nx = 1\n"
    triple = (("NAME", "x"), ("OP", "="), ("NUMBER", "1"))
    matches = [o for o in occurrences(source) if o.feature == triple]
    assert [(o.start_line, o.end_line) for o in matches] == [(1, 1), (2, 2)]
    assert triple in features(source)
    assert len(features(source)) < len(occurrences(source))

def test_template_matching_is_exact_and_keeps_original_line_numbers() -> None:
    source = "# header\n" + TEMPLATE + "from typing import Iterable  \n" + TEMPLATE
    assert template_lines(source, TEMPLATE) == frozenset({2, 4})
    assert template_lines(source, "") == frozenset()

def test_multiline_template_requires_a_complete_contiguous_match() -> None:
    template = "import math\nimport sys\n"
    source = "import math\nx = 1\nimport sys\nimport math\nimport sys\n"
    assert template_lines(source, template) == frozenset({4, 5})
    assert template_lines("import math\n", template) == frozenset()

def test_template_windows_are_removed_without_bridging_surrounding_code() -> None:
    source = "left = 1\n" + TEMPLATE + "right = 2\n"
    result = occurrences(source, template=TEMPLATE)
    assert [(o.start_line, o.end_line) for o in result] == [(1, 1), (3, 3)]
    assert [o.feature for o in result] == [
        (("NAME", "left"), ("OP", "="), ("NUMBER", "1")),
        (("NAME", "right"), ("OP", "="), ("NUMBER", "2")),
    ]

def test_template_exclusion_can_be_disabled() -> None:
    assert features(TEMPLATE, template=TEMPLATE) == frozenset()
    assert features(TEMPLATE, template=TEMPLATE, exclude_template=False) == features(TEMPLATE)
    assert features(TEMPLATE)

def test_multiline_token_keeps_its_original_range() -> None:
    source = '# header\ntext = """first\nsecond\nthird"""\n'
    string_token = next(t for t in source_tokens(source) if t.value[0] == "STRING")
    assert (string_token.start_line, string_token.end_line) == (2, 4)
    assert [(o.start_line, o.end_line) for o in occurrences(source)] == [(2, 4)]

def test_window_intersecting_template_inside_multiline_token_is_excluded() -> None:
    source = 'text = """first\n' + TEMPLATE + 'last"""\n'
    assert occurrences(source)
    assert occurrences(source, template=TEMPLATE) == []

def test_prepared_corpus_has_valid_features_and_original_coordinates() -> None:
    data = Path(__file__).parent.parent / "data"
    assignments = json.loads((data / "lab2_assignments.json").read_text(encoding="utf-8"))
    templates = {
        (a["assignment_id"], t["template_id"], t["version"]): t["source"]
        for a in assignments["assignments"] for t in a["templates"]
    }
    rows = [json.loads(line) for line in (data / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    index = {r["submission_id"]: r for r in rows}
    for row in rows:
        template = templates[(row["assignment_id"], row["template_id"], row["template_version"])]
        source = row["source"]
        excluded = template_lines(source, template)
        result = occurrences(source, template=template)
        assert result
        for occurrence in result:
            assert 1 <= occurrence.start_line <= occurrence.end_line <= len(source.splitlines())
            assert not excluded.intersection(range(occurrence.start_line, occurrence.end_line + 1))
        if row["parent_id"]:
            parent = index[row["parent_id"]]
            same_features = features(source, template) == features(parent["source"], template)
            assert same_features == (row["transformation"] != "rename")
