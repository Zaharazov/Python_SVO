from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from ..jobs.models import AnalysisJob, JobStatus
from ..jobs.repository import JobError
from ..schemas import SubmissionInput

Identifier = Annotated[str, StringConstraints(pattern=r"\S")]
SubmissionRequest = SubmissionInput

class DecisionRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    outcome: Literal["no_issue", "needs_clarification", "policy_violation"]
    rationale: str = ""

    @model_validator(mode="after")
    def require_rationale(self) -> "DecisionRequest":
        if self.outcome == "policy_violation" and not self.rationale.strip():
            raise ValueError("Для policy_violation требуется непустое обоснование")
        return self

class AnalysisRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    analyzer_id: Identifier
    config_version: Identifier = "1"
    mode: Literal["baseline", "stub"] = "baseline"

class SubmissionResponse(BaseModel):
    status: Literal["accepted", "duplicate"]
    submission_id: str
    submission_hash: str

class JobResponse(BaseModel):
    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: JobError | None = None

    @classmethod
    def from_job(cls, job: AnalysisJob, error: JobError | None = None) -> "JobResponse":
        return cls(**asdict(job), error=error)

class AnalysisResponse(JobResponse):
    created: bool