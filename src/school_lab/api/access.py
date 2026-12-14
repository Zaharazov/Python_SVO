from typing import Protocol

from ..jobs.models import AnalysisJob
from ..models import AnalysisReport, Submission
from .auth import Principal

class SubmissionReader(Protocol):
    async def get(self, submission_id: str) -> Submission | None: ...

class JobReader(Protocol):
    async def get(self, job_id: str) -> AnalysisJob | None: ...

class ReportReader(Protocol):
    async def get_report_by_id(self, report_id: str) -> AnalysisReport | None: ...

class ObjectNotFoundError(LookupError):
    def __init__(self) -> None:
        super().__init__("Объект не найден")

class AccessService:
    def __init__(self, submissions: SubmissionReader, jobs: JobReader, reports: ReportReader | None = None) -> None:
        self.submissions = submissions
        self.jobs = jobs
        self.reports = reports

    async def report(self, principal: Principal, report_id: str, *, write: bool = False) -> AnalysisReport:
        if self.reports is None or (write and principal.role != "teacher"):
            raise ObjectNotFoundError()
        value = await self.reports.get_report_by_id(report_id)
        if value is None:
            raise ObjectNotFoundError()
        await self.submission(principal, value.submission_id)
        return value

    @staticmethod
    def require_submission(principal: Principal, value: Submission) -> None:
        allowed = (
            value.student_id == principal.student_id if principal.role == "student"
            else value.assignment_id in principal.assignment_ids
        )
        if not allowed:
            raise ObjectNotFoundError()

    async def submission(self, principal: Principal, submission_id: str) -> Submission:
        value = await self.submissions.get(submission_id)
        if value is None:
            raise ObjectNotFoundError()
        self.require_submission(principal, value)
        return value

    async def job(self, principal: Principal, job_id: str) -> AnalysisJob:
        job = await self.jobs.get(job_id)
        if job is None:
            raise ObjectNotFoundError()
        await self.submission(principal, job.submission_id)
        return job

    async def check_submission_input(self, principal: Principal, value: Submission) -> None:
        self.require_submission(principal, value)
        previous = await self.submissions.get(value.submission_id)
        if previous is not None:
            self.require_submission(principal, previous)