from collections.abc import Hashable, Set
from dataclasses import dataclass
from typing import Literal

from .features import Feature, Occurrence, occurrences, template_lines

@dataclass(frozen=True, slots=True)
class Evidence:
    feature: Feature
    left_lines: tuple[int, int]
    right_lines: tuple[int, int]

@dataclass(frozen=True, slots=True)
class ComparisonResult:
    score: float | None
    status: Literal["ok", "insufficient_data"]
    evidence: tuple[Evidence, ...]
    template: str
    left_template_lines: tuple[int, ...]
    right_template_lines: tuple[int, ...]
    right_template: str = ""

def jaccard(a: Set[Hashable], b: Set[Hashable]) -> float | None:
    intersection_size = len(a & b)
    union_size = len(a) + len(b) - intersection_size
    return intersection_size / union_size if union_size else None

def _evidence(
    left: list[Occurrence], right: list[Occurrence], limit: int,
) -> tuple[Evidence, ...]:
    if limit < 0:
        raise ValueError("limit должен быть неотрицательным")
    a: dict[Feature, Occurrence] = {}
    b: dict[Feature, Occurrence] = {}
    for occurrence in left:
        a.setdefault(occurrence.feature, occurrence)
    for occurrence in right:
        b.setdefault(occurrence.feature, occurrence)
    return tuple(
        Evidence(feature, (a[feature].start_line, a[feature].end_line),
                 (b[feature].start_line, b[feature].end_line))
        for feature in sorted(a.keys() & b.keys())[:limit]
    )

def evidence_for(
    left: str, right: str, limit: int = 3, *, template: str = "", n: int = 3,
) -> tuple[Evidence, ...]:
    return _evidence(
        occurrences(left, template=template, n=n),
        occurrences(right, template=template, n=n), limit,
    )

def compare_sources(
    left: str, right: str, template: str = "", n: int = 3, evidence_limit: int = 3,
    *, right_template: str | None = None,
) -> ComparisonResult:
    right_template = template if right_template is None else right_template
    a = occurrences(left, template=template, n=n)
    b = occurrences(right, template=right_template, n=n)
    score = jaccard(frozenset(o.feature for o in a), frozenset(o.feature for o in b))
    return ComparisonResult(
        score=score,
        status="insufficient_data" if score is None else "ok",
        evidence=_evidence(a, b, evidence_limit),
        template=template,
        left_template_lines=tuple(sorted(template_lines(left, template))),
        right_template_lines=tuple(sorted(template_lines(right, right_template))),
        right_template=right_template,
    )