from dataclasses import asdict
from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from ..hashing import stable_hash
from .comparison import compare_sources
from .configuration import AnalyzerConfig, AssignmentCatalog
from .models import Identifier

class _DiagnosticCase(TypedDict):
    case_id: str
    derivation_relation: bool
    template_only: bool
    left_source: str
    right_source: str
    origin: str
    explanation: str
    assignment_id: NotRequired[str]
    provenance: NotRequired[dict[str, dict[str, str | None]]]
    outcomes: NotRequired[list[dict[str, object]]]

class EvaluationReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    method: Literal["token-jaccard"]
    analyzer_config: AnalyzerConfig
    assignments: AssignmentCatalog
    threshold: float = Field(ge=0, allow_inf_nan=False)
    threshold_selection: Literal["max_f1_on_tuning; larger_threshold_on_tie"]
    corpus_hash: Identifier
    pairs_hash: Identifier

def run_diagnostics(evaluation: object) -> dict[str, object]:
    reference = EvaluationReference.model_validate(evaluation)
    assignment = reference.assignments.get_assignment("squares")
    if not assignment.templates:
        raise ValueError("Для диагностики нужен разрешённый шаблон задания squares")
    template = assignment.templates[0]
    config = reference.analyzer_config
    prefix = template.source.rstrip("\n") + "\n\n"
    cases: list[_DiagnosticCase] = [
        {
            "case_id": "derived_restructured", "derivation_relation": True, "template_only": False,
            "left_source": prefix + "def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
            "right_source": prefix + "solve = lambda items: sum(map(lambda entry: pow(entry, 2), filter(lambda entry: entry >= 0, items)))\n",
            "origin": "Правый вариант построен из левого заменой функции и генератора на lambda/map/filter и pow; общий синтетический предок",
            "explanation": "FN возможен: значительное преобразование производного решения разрушает общие токеновые 3-граммы, хотя отношение происхождения известно.",
        },
        {
            "case_id": "independent_identical", "derivation_relation": False, "template_only": False,
            "left_source": prefix + "def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
            "right_source": prefix + "def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
            "origin": "Контрольный сценарий: два независимых автора получили одну и ту же стандартную короткую реализацию; общего предка по сценарию нет",
            "explanation": "FP возможен: совпадение представлений не позволяет отличить независимо полученный одинаковый код от производного решения. Независимость задана сценарием, а не установлена анализатором.",
        },
        {
            "case_id": "allowed_template", "derivation_relation": False, "template_only": True,
            "left_source": prefix + "left = 1\n",
            "right_source": prefix + "right = 2\n",
            "origin": "Независимые короткие контрольные фрагменты с одним разрешённым шаблоном; не полные решения задания",
            "explanation": "FP возможен при отключённом исключении шаблона: общий разрешённый фрагмент повышает score. Базовая конфигурация исключает его окна.",
        },
        {
            "case_id": "independent_similar_with_template", "derivation_relation": False, "template_only": False,
            "left_source": prefix + "def solve(values):\n    total = 0\n    for value in values:\n        if value >= 0:\n            total += value * value\n    return total\n",
            "right_source": prefix + "def solve(values):\n    return sum(value ** 2 for value in values if value >= 0)\n",
            "origin": "Гипотетический контрольный сценарий: решения через цикл и генератор заданы независимыми, оба используют разрешённый шаблон; это синтетическая разметка, а не установленная история реальных работ",
            "explanation": "FP возможен и после исключения шаблона: стандартные имя функции, цикл и проверка неотрицательности оставляют общие 3-граммы в разных реализациях. Шаблон исключён штатно; template_only=False, так как совпадения есть и вне него.",
        },
    ]
    baseline_errors = ablation_errors = 0
    for case in cases:
        case["assignment_id"] = assignment.assignment_id
        left_id, right_id = case["case_id"] + "-left", case["case_id"] + "-right"
        related = case["derivation_relation"]
        case["provenance"] = {
            "left": {"submission_id": left_id, "student_id": left_id, "family_id": left_id, "parent_id": None},
            "right": {"submission_id": right_id, "student_id": right_id,
                      "family_id": left_id if related else right_id, "parent_id": left_id if related else None},
        }
        outcomes = []
        for exclude_template in ([True, False] if case["template_only"] else [True]):
            result = compare_sources(
                case["left_source"], case["right_source"], template=template.source if exclude_template else "",
                n=config.shingle_size, evidence_limit=config.evidence_limit,
            )
            predicted = None if result.score is None else result.score >= reference.threshold
            kind = ("abstention" if predicted is None else
                    "fp" if predicted and not related else "fn" if related and not predicted else None)
            outcomes.append({
                "configuration": "baseline" if exclude_template else "template_exclusion_disabled",
                "exclude_template": exclude_template,
                **asdict(result), "review_required": predicted, "error_kind": kind,
                "threshold": reference.threshold,
            })
            if kind in ("fp", "fn"):
                if exclude_template:
                    baseline_errors += 1
                else:
                    ablation_errors += 1
        case["outcomes"] = outcomes
    return {
        "schema_version": 1,
        "scope": "separate_synthetic_diagnostics; not_evaluation_metrics",
        "source_evaluation_hash": stable_hash(evaluation),
        "source_corpus_hash": reference.corpus_hash, "source_pairs_hash": reference.pairs_hash,
        "threshold": reference.threshold, "threshold_selection": reference.threshold_selection,
        "analyzer_config": config.model_dump(), "allowed_template": template.model_dump(),
        "cases": cases,
        "summary": {"cases": len(cases), "baseline_errors": baseline_errors, "ablation_errors": ablation_errors},
        "limitations": "Это заданные диагностические сценарии; число ошибок зависит от фиксированного порога. Порог и основной оценочный набор не изменяются.",
    }