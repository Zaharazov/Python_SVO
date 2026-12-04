from pathlib import Path

import pytest

from school_lab.errors import ErrorCode, SubmissionError
from school_lab.similarity.configuration import load_assignments, load_config
from school_lab.similarity.models import Submission
from school_lab.similarity.repositories import InMemorySubmissionRepository
from school_lab.similarity.service import ComparisonService
from school_lab.similarity.sources import SubmissionSource

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def repository() -> InMemorySubmissionRepository:
    return InMemorySubmissionRepository(load_assignments(DATA / "lab2_assignments.json"))

@pytest.fixture
def sample() -> Submission:
    return Submission(
        submission_id="s1", student_id="alice", assignment_id="squares",
        family_id="family-a", source="x = 1\n", template_id="iterable", template_version="1",
    )

def test_accept_and_get(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    assert repository.get("missing") is None
    assert repository.add(sample) == "accepted"
    assert repository.get(sample.submission_id) == sample

def test_identical_repeat_is_duplicate(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    repository.add(sample)
    assert repository.add(Submission.model_validate(sample.model_dump())) == "duplicate"
    assert list(repository.iter_by_assignment("squares")) == [sample]

@pytest.mark.parametrize("changes", [{"source": "y = 2\n"}, {"student_id": "bob"}, {"origin": "changed"}])
def test_conflict_does_not_overwrite_saved_submission(repository: InMemorySubmissionRepository, sample: Submission, changes: dict[str, object]) -> None:
    repository.add(sample)
    changed = Submission.model_validate({**sample.model_dump(), **changes})
    with pytest.raises(SubmissionError) as error:
        repository.add(changed)
    assert error.value.code == ErrorCode.CONFLICT
    assert repository.get(sample.submission_id) == sample

def test_new_version_of_same_student_is_preserved(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    newer = Submission.model_validate({**sample.model_dump(), "submission_id": "s2", "parent_id": "s1", "source": "x = 2\n"})
    repository.add(sample)
    assert repository.add(newer) == "accepted"
    assert list(repository.iter_by_assignment("squares")) == [sample, newer]

def test_iteration_filters_assignment(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    other = Submission.model_validate({**sample.model_dump(), "submission_id": "other", "assignment_id": "other-task"})
    repository.add(sample)
    repository.add(other)
    assert list(repository.iter_by_assignment("squares")) == [sample]
    assert list(repository.iter_by_assignment("other-task")) == [other]
    assert list(repository.iter_by_assignment("missing")) == []

@pytest.mark.parametrize("changes", [
    {"assignment_id": "missing"}, {"template_id": "missing"},
    {"template_version": "2"}, {"template_version": None}, {"template_id": None},
])
def test_invalid_reference_is_not_stored(repository: InMemorySubmissionRepository, sample: Submission, changes: dict[str, object]) -> None:
    invalid = Submission.model_validate({**sample.model_dump(), **changes})
    with pytest.raises(SubmissionError) as error:
        repository.add(invalid)
    assert error.value.code == ErrorCode.SCHEMA_ERROR
    assert repository.get(sample.submission_id) is None

def test_no_template_is_allowed(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    value = Submission.model_validate({**sample.model_dump(), "template_id": None, "template_version": None})
    assert repository.add(value) == "accepted"

def test_separate_repositories_do_not_share_records(repository: InMemorySubmissionRepository, sample: Submission) -> None:
    repository.add(sample)
    other = InMemorySubmissionRepository(repository.assignments)
    assert other.get(sample.submission_id) is None

def test_corpus_can_be_streamed_into_repository_and_compared(repository: InMemorySubmissionRepository) -> None:
    with SubmissionSource(DATA / "lab2_submissions.jsonl").open() as records:
        for record in records:
            assert record.error is None and record.submission is not None
            assert repository.add(record.submission) == "accepted"
    assert len(list(repository.iter_by_assignment("squares"))) == 30
    config = load_config(DATA / "lab2_config.json")
    query = repository.get("tuning-0-0")
    assert query is not None
    template = repository.assignments.get_template(query.assignment_id, query.template_id, query.template_version)
    assert template is not None
    service = ComparisonService(repository, n=config.shingle_size, evidence_limit=config.evidence_limit, implementation_version=config.implementation_version)
    result = service.top_k(query.submission_id, k=config.top_k, template=template.source)
    assert len(result.matches) == config.top_k
    assert any(m.submission_id == "tuning-0-1" and m.comparison.score == 1.0 for m in result.matches)
    assert all(m.submission_id not in {"tuning-0-0", "tuning-0-4"} for m in result.matches)