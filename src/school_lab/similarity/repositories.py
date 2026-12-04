from collections.abc import Iterator
from typing import Literal

from ..errors import ErrorCode, SubmissionError
from .configuration import AssignmentCatalog
from .models import Submission

class InMemorySubmissionRepository:
    def __init__(self, assignments: AssignmentCatalog) -> None:
        self.assignments = assignments
        self._items: dict[str, Submission] = {}

    def get(self, submission_id: str) -> Submission | None:
        return self._items.get(submission_id)

    def add(self, submission: Submission) -> Literal["accepted", "duplicate"]:
        previous = self.get(submission.submission_id)
        if previous is not None:
            if previous == submission:
                return "duplicate"
            raise SubmissionError(ErrorCode.CONFLICT, "submission_id", "Для новой версии требуется новый ID")
        self.assignments.get_template(
            submission.assignment_id, submission.template_id, submission.template_version,
        )
        self._items[submission.submission_id] = submission
        return "accepted"

    def iter_by_assignment(self, assignment_id: str) -> Iterator[Submission]:
        return (s for s in self._items.values() if s.assignment_id == assignment_id)