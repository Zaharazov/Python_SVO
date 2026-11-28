import copy

import pytest

from school_lab.adapters import SubmissionAdapter
from school_lab.errors import SubmissionError
from school_lab.repositories import InMemorySubmissionRepository

def test_accept_payload_converts_dto_to_domain(
    adapter: SubmissionAdapter, repository: InMemorySubmissionRepository, raw: dict[str, object]
) -> None:
    before = copy.deepcopy(raw)
    result = adapter.accept_payload(raw)
    assert result.status == "accepted"
    assert result.submission.student_id == "student-100"
    assert repository.get("sub-100") is not None
    assert raw == before

def test_accept_payload_invalid_saves_nothing(
    adapter: SubmissionAdapter, repository: InMemorySubmissionRepository, raw: dict[str, object]
) -> None:
    raw["student_id"] = ""
    with pytest.raises(SubmissionError):
        adapter.accept_payload(raw)
    assert len(repository) == 0