from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import ValidationError

from ..errors import ErrorCode, SubmissionError
from ..sources import JSONLSource, SourceRecord
from .models import Submission, SubmissionRecord

def _validate_records(records: Iterator[SourceRecord]) -> Iterator[SubmissionRecord]:
    for record in records:
        if record.error is not None:
            yield SubmissionRecord(record.line_no, error=record.error)
            continue
        try:
            submission = Submission.model_validate(record.raw)
        except ValidationError as exc:
            first = exc.errors(include_url=False, include_context=False)[0]
            field = ".".join(str(part) for part in first["loc"]) or "submission"
            error = SubmissionError(ErrorCode.SCHEMA_ERROR, field, first["msg"])
            yield SubmissionRecord(record.line_no, error=error)
        else:
            yield SubmissionRecord(record.line_no, submission=submission)

class SubmissionSource:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def open(self) -> Iterator[Iterator[SubmissionRecord]]:
        with JSONLSource(self.path).open() as records:
            yield _validate_records(records)
