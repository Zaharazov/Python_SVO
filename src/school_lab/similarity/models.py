from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from ..errors import SubmissionError

Identifier = Annotated[str, StringConstraints(pattern=r"\S")]

class Submission(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    submission_id: Identifier
    student_id: Identifier
    assignment_id: Identifier
    family_id: Identifier
    source: str
    parent_id: Identifier | None = None
    transformation: Identifier | None = None
    origin: Identifier | None = None
    split: Identifier | None = None
    template_id: Identifier | None = None
    template_version: Identifier | None = None

@dataclass(frozen=True, slots=True)
class SubmissionRecord:
    line_no: int
    submission: Submission | None = None
    error: SubmissionError | None = None