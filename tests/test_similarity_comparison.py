import json
from pathlib import Path

import pytest

from school_lab.similarity.comparison import compare_sources, evidence_for, jaccard
from school_lab.similarity.features import InvalidSource, occurrences

TEMPLATE = "from typing import Iterable\n"

@pytest.mark.parametrize(
    "left,right,expected",
    [
        (set(), set(), None),
        (set(), {1}, 0.0),
        ({1}, set(), 0.0),
        ({1, 2}, {1, 2}, 1.0),
        ({1, 2}, {3, 4}, 0.0),
        ({1, 2, 3}, {2, 3, 4}, 0.5),
    ],
)
def test_jaccard_matches_hand_calculated_values(
    left: set[int], right: set[int], expected: float | None,
) -> None:
    assert jaccard(left, right) == expected
    assert jaccard(frozenset(left), frozenset(right)) == expected

def test_exact_copy_has_maximal_nonempty_similarity() -> None:
    source = TEMPLATE + "\ndef solve(values):\n    return sum(values)\n"
    result = compare_sources(source, source, template=TEMPLATE)
    assert result.score == 1.0
    assert result.status == "ok"
    assert result.evidence

def test_comments_shift_evidence_without_changing_score() -> None:
    result = compare_sources("x = 1\n", "# comment\nx=1\n")
    assert result.score == 1.0
    assert len(result.evidence) == 1
    assert result.evidence[0].left_lines == (1, 1)
    assert result.evidence[0].right_lines == (2, 2)

@pytest.mark.parametrize("left,right", [("", ""), ("", "# comment\n"), (TEMPLATE, TEMPLATE)])
def test_empty_union_produces_insufficient_data(left: str, right: str) -> None:
    result = compare_sources(left, right, template=TEMPLATE)
    assert result.score is None
    assert result.status == "insufficient_data"
    assert result.evidence == ()

@pytest.mark.parametrize("left,right", [("", "x = 1\n"), ("x = 1\n", "")])
def test_one_empty_side_has_zero_score(left: str, right: str) -> None:
    result = compare_sources(left, right)
    assert result.score == 0.0
    assert result.status == "ok"
    assert result.evidence == ()

def test_only_shared_template_is_reported_separately() -> None:
    result = compare_sources(TEMPLATE + "x = 1\n", "# header\n" + TEMPLATE + "y = 2\n", template=TEMPLATE)
    assert result.score == 0.0
    assert result.evidence == ()
    assert result.template == TEMPLATE
    assert result.left_template_lines == (1,)
    assert result.right_template_lines == (2,)

def test_template_only_inputs_retain_template_information() -> None:
    result = compare_sources(TEMPLATE, TEMPLATE, template=TEMPLATE)
    assert result.score is None
    assert result.left_template_lines == result.right_template_lines == (1,)

def test_repeated_features_use_first_occurrence() -> None:
    result = evidence_for("x = 1\nx = 1\n", "# header\nx = 1\nx = 1\n", limit=10)
    triple = (("NAME", "x"), ("OP", "="), ("NUMBER", "1"))
    item = next(e for e in result if e.feature == triple)
    assert item.left_lines == (1, 1)
    assert item.right_lines == (2, 2)

def test_evidence_limit_does_not_change_score() -> None:
    source = "a = b + c\n"
    limited = compare_sources(source, source, evidence_limit=1)
    full = compare_sources(source, source, evidence_limit=10)
    omitted = compare_sources(source, source, evidence_limit=0)
    assert limited.score == full.score == omitted.score == 1.0
    assert len(limited.evidence) == 1
    assert len(full.evidence) == 3
    assert omitted.evidence == ()
    assert limited.evidence == full.evidence[:1]
    assert [e.feature for e in full.evidence] == sorted(e.feature for e in full.evidence)
    assert evidence_for(source, source, limit=1) == limited.evidence

def test_negative_evidence_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="limit"):
        evidence_for("", "", limit=-1)
    with pytest.raises(ValueError, match="limit"):
        compare_sources("", "", evidence_limit=-1)

def test_swapping_sources_swaps_evidence_coordinates() -> None:
    left, right = "x = 1\n", "# comment\nx = 1\n"
    forward = compare_sources(left, right)
    backward = compare_sources(right, left)
    assert forward.score == backward.score
    assert [(e.feature, e.left_lines, e.right_lines) for e in forward.evidence] == [
        (e.feature, e.right_lines, e.left_lines) for e in backward.evidence
    ]

@pytest.mark.parametrize("left,right", [("def broken(:\n", "x=1\n"), ("x=1\n", "def broken(:\n")])
def test_invalid_source_is_not_silently_scored(left: str, right: str) -> None:
    with pytest.raises(InvalidSource):
        compare_sources(left, right)

def test_prepared_pairs_have_valid_score_and_original_evidence() -> None:
    data = Path(__file__).parent.parent / "data"
    assignments = json.loads((data / "lab2_assignments.json").read_text(encoding="utf-8"))
    templates = {
        (a["assignment_id"], t["template_id"], t["version"]): t["source"]
        for a in assignments["assignments"] for t in a["templates"]
    }
    rows = [json.loads(line) for line in (data / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]
    index = {r["submission_id"]: r for r in rows}
    pairs = [json.loads(line) for line in (data / "lab2_pairs.jsonl").read_text(encoding="utf-8").splitlines()]
    for pair in pairs:
        left, right = index[pair["left"]], index[pair["right"]]
        template = templates[(left["assignment_id"], left["template_id"], left["template_version"])]
        result = compare_sources(left["source"], right["source"], template=template)
        assert result.score is not None and 0 <= result.score <= 1
        if pair["template_only"]:
            assert result.score == 0.0
            assert result.evidence == ()
            assert result.left_template_lines and result.right_template_lines
        for e in result.evidence:
            for row, lines, excluded in (
                (left, e.left_lines, result.left_template_lines),
                (right, e.right_lines, result.right_template_lines),
            ):
                start, end = lines
                assert 1 <= start <= end <= len(row["source"].splitlines())
                assert not set(excluded).intersection(range(start, end + 1))
                assert any(
                    o.feature == e.feature and (o.start_line, o.end_line) == lines
                    for o in occurrences(row["source"], template=template)
                )

def test_each_side_can_exclude_its_own_template() -> None:
    left = "import math\nx = 1\n"
    right = "import sys\nx = 1\n"
    result = compare_sources(left, right, template="import math\n", right_template="import sys\n")
    assert result.score == 1.0
    assert result.left_template_lines == result.right_template_lines == (1,)
    assert result.template == "import math\n" and result.right_template == "import sys\n"
    assert result.evidence[0].left_lines == result.evidence[0].right_lines == (2, 2)