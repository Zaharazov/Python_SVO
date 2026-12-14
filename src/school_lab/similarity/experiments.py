import platform
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter

from ..hashing import stable_hash
from ..parser import decode_json
from ..sources import JSONLSource
from .configuration import AnalyzerConfig, AssignmentCatalog
from .evaluation import choose_threshold, metrics
from .features import InvalidSource
from .models import Identifier, Submission
from .repositories import InMemorySubmissionRepository
from .service import ComparisonService, eligible
from .sources import SubmissionSource

class LabelledPair(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    left: Identifier
    right: Identifier
    split: Literal["tuning", "evaluation"]
    derivation_relation: bool
    template_only: bool
    rationale: str | None = None


class SplitPart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    family_ids: list[Identifier]
    submission_ids: list[Identifier]

def run_experiment(
    corpus_path: Path, pairs_path: Path, split_path: Path,
    assignments: AssignmentCatalog, config: AnalyzerConfig,
) -> dict[str, object]:
    repository = InMemorySubmissionRepository(assignments)
    submissions = {}
    with SubmissionSource(corpus_path).open() as records:
        for record in records:
            if record.error is not None:
                raise ValueError(f"Строка корпуса {record.line_no}: {record.error}")
            submission = record.submission
            if submission is None:
                raise ValueError(f"Строка корпуса {record.line_no}: отсутствует сдача")
            if submission.submission_id in submissions:
                raise ValueError("Повтор submission_id в оценочном корпусе")
            repository.add(submission)
            submissions[submission.submission_id] = submission
    split = TypeAdapter(dict[str, SplitPart]).validate_python(
        decode_json(split_path.read_text(encoding="utf-8")), strict=True,
    )
    if set(split) != {"tuning", "evaluation"}:
        raise ValueError("Нужны части tuning и evaluation")
    seen_ids: set[str] = set()
    seen_families: set[str] = set()
    membership = {}
    for name, part in split.items():
        ids, families = set(part.submission_ids), set(part.family_ids)
        if len(ids) != len(part.submission_ids) or len(families) != len(part.family_ids):
            raise ValueError("Повторы в разбиении")
        if seen_ids & ids or seen_families & families:
            raise ValueError("Утечка сдач или семейств между частями")
        if not ids <= submissions.keys():
            raise ValueError("Разбиение ссылается на неизвестную сдачу")
        if families != {submissions[identifier].family_id for identifier in ids}:
            raise ValueError("Семейства разбиения не соответствуют корпусу")
        if any(submissions[identifier].split != name for identifier in ids):
            raise ValueError("Часть сдачи не соответствует разбиению")
        membership.update({identifier: name for identifier in ids})
        seen_ids.update(ids)
        seen_families.update(families)
    if seen_ids != submissions.keys():
        raise ValueError("Разбиение должно покрывать весь корпус")
    for submission in submissions.values():
        if submission.parent_id is not None:
            parent = submissions.get(submission.parent_id)
            if parent is None or parent.family_id != submission.family_id or parent.split != submission.split:
                raise ValueError("Некорректная ссылка на родительскую сдачу")
    pairs: dict[str, list[LabelledPair]] = {"tuning": [], "evaluation": []}
    seen_pairs = set()
    with JSONLSource(pairs_path).open() as pair_records:
        for pair_record in pair_records:
            if pair_record.error is not None:
                raise ValueError(f"Строка пар {pair_record.line_no}: {pair_record.error}")
            pair = LabelledPair.model_validate(pair_record.raw)
            left, right = submissions.get(pair.left), submissions.get(pair.right)
            if left is None or right is None or not eligible(left, right):
                raise ValueError("Недопустимая пара или неизвестная сдача")
            if membership[pair.left] != pair.split or membership[pair.right] != pair.split:
                raise ValueError("Пара пересекает части разбиения или имеет неверный split")
            key = frozenset((pair.left, pair.right))
            if key in seen_pairs:
                raise ValueError("Повтор размеченной пары")
            seen_pairs.add(key)
            if pair.derivation_relation != (left.family_id == right.family_id):
                raise ValueError("Разметка происхождения не соответствует семействам")
            if pair.template_only and pair.derivation_relation:
                raise ValueError("Производная пара не может иметь отметку template_only")
            pairs[pair.split].append(pair)
    if not all(pairs.values()):
        raise ValueError("В каждой части нужны размеченные пары")

    def template_for(submission: Submission) -> str:
        template = assignments.get_template(submission.assignment_id, submission.template_id, submission.template_version)
        return template.source if template is not None else ""

    service = ComparisonService(
        repository, n=config.shingle_size, evidence_limit=config.evidence_limit,
        implementation_version=config.implementation_version, template_resolver=template_for,
    )

    def score_pairs(name: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for pair in pairs[name]:
            row = pair.model_dump()
            try:
                row.update(asdict(service.compare(pair.left, pair.right)))
            except InvalidSource as exc:
                row.update(score=None, status="invalid_source", evidence=[], message=str(exc))
            results.append(row)
        return results

    tuning = score_pairs("tuning")
    threshold, tuning_metrics = choose_threshold([(r["derivation_relation"], r["score"]) for r in tuning])
    evaluation = score_pairs("evaluation")
    evaluation_metrics = metrics([(r["derivation_relation"], r["score"]) for r in evaluation], threshold)
    errors = []
    for row in tuning + evaluation:
        row["review_required"] = None if row["score"] is None else row["score"] >= threshold
        if row["split"] == "evaluation":
            if row["score"] is None:
                errors.append({**row, "kind": "abstention"})
            elif row["review_required"] != row["derivation_relation"]:
                errors.append({**row, "kind": "fp" if row["review_required"] else "fn"})
    return {
        "schema_version": 1,
        "method": config.method,
        "analyzer_config": config.model_dump(),
        "assignments": assignments.model_dump(mode="json"),
        "corpus_hash": stable_hash({key: value.model_dump() for key, value in submissions.items()}),
        "pairs_hash": stable_hash({name: [p.model_dump() for p in rows] for name, rows in pairs.items()}),
        "split": {name: part.model_dump() for name, part in split.items()},
        "threshold": threshold,
        "threshold_selection": "max_f1_on_tuning; larger_threshold_on_tie",
        "abstention_policy": "excluded_from_confusion_matrix; reported_separately",
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "tuning_metrics": tuning_metrics,
        "evaluation_metrics": evaluation_metrics,
        "results": {"tuning": tuning, "evaluation": evaluation},
        "errors": errors,
    }