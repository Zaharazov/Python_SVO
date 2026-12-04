import json
from pathlib import Path

from school_lab.similarity.configuration import load_assignments
from school_lab.similarity.features import features
from school_lab.similarity.models import Submission
from school_lab.similarity.service import eligible

DATA = Path(__file__).parent.parent / "data"

def corpus() -> list[Submission]:
    return [Submission.model_validate_json(line) for line in (DATA / "lab2_submissions.jsonl").read_text(encoding="utf-8").splitlines()]

def test_corpus_has_required_size_unique_ids_and_provenance() -> None:
    rows = corpus()
    index = {s.submission_id: s for s in rows}
    assert len(rows) == len(index) >= 30
    assert len({s.student_id for s in rows}) > 1
    catalog = load_assignments(DATA / "lab2_assignments.json")
    for submission in rows:
        assert submission.origin and submission.transformation and submission.split
        catalog.get_template(submission.assignment_id, submission.template_id, submission.template_version)
        if submission.parent_id is not None:
            parent = index[submission.parent_id]
            assert parent.family_id == submission.family_id
            assert parent.split == submission.split

def test_split_covers_corpus_without_family_leakage() -> None:
    rows = corpus()
    split = json.loads((DATA / "lab2_split.json").read_text(encoding="utf-8"))
    seen_ids, seen_families = set(), set()
    for name, part in split.items():
        ids, families = set(part["submission_ids"]), set(part["family_ids"])
        assert len(ids) == len(part["submission_ids"])
        assert not seen_ids & ids and not seen_families & families
        assert ids == {s.submission_id for s in rows if s.split == name}
        assert families == {s.family_id for s in rows if s.split == name}
        seen_ids.update(ids)
        seen_families.update(families)
    assert seen_ids == {s.submission_id for s in rows}
    assert set(split) == {"tuning", "evaluation"}

def test_pair_labels_references_and_template_examples() -> None:
    index = {s.submission_id: s for s in corpus()}
    pairs = [json.loads(line) for line in (DATA / "lab2_pairs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(pairs) >= 40
    assert sum(p["template_only"] for p in pairs) >= 5
    seen = set()
    labels = set()
    catalog = load_assignments(DATA / "lab2_assignments.json")
    for pair in pairs:
        left, right = index[pair["left"]], index[pair["right"]]
        assert eligible(left, right)
        assert left.split == right.split == pair["split"]
        assert type(pair["derivation_relation"]) is bool and type(pair["template_only"]) is bool
        assert pair["derivation_relation"] == (left.family_id == right.family_id)
        assert pair["rationale"]
        key = frozenset((pair["left"], pair["right"]))
        assert key not in seen
        seen.add(key)
        labels.add(pair["derivation_relation"])
        if pair["template_only"]:
            assert not pair["derivation_relation"]
            template = catalog.get_template(left.assignment_id, left.template_id, left.template_version)
            assert template is not None and template.source in left.source and template.source in right.source
            assert not features(left.source, template.source) & features(right.source, template.source)
    assert labels == {True, False}