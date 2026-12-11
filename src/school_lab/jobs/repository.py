from datetime import datetime
from dataclasses import dataclass
from typing import Protocol

from ..models import AnalysisReport
from .models import AnalysisJob, JobStatus

@dataclass(frozen=True, slots=True)
class JobError:
    code: str
    message: str

class JobRepository(Protocol):
    def get(self, job_id: str) -> AnalysisJob | None: ...

    def add(self, job: AnalysisJob) -> None: ...

    def transition(self, job_id: str, status: JobStatus, *, at: datetime | None = None) -> AnalysisJob: ...

    def complete(self, job_id: str, report: AnalysisReport) -> AnalysisJob: ...

    def fail(self, job_id: str, status: JobStatus, error: JobError) -> AnalysisJob: ...

    def get_report(self, job_id: str) -> AnalysisReport | None: ...

    def get_error(self, job_id: str) -> JobError | None: ...

class InMemoryJobRepository:
    def __init__(self) -> None:
        self._items: dict[str, AnalysisJob] = {}
        self._reports: dict[str, AnalysisReport] = {}
        self._errors: dict[str, JobError] = {}

    def get(self, job_id: str) -> AnalysisJob | None:
        return self._items.get(job_id)

    def add(self, job: AnalysisJob) -> None:
        if job.status != JobStatus.PENDING:
            raise ValueError("Добавить можно только pending-задание")
        if job.job_id in self._items:
            raise ValueError("Идентификатор задания уже сохранён")
        self._items[job.job_id] = job

    def transition(self, job_id: str, status: JobStatus, *, at: datetime | None = None) -> AnalysisJob:
        if status == JobStatus.SUCCEEDED:
            raise ValueError("Для succeeded требуется complete() с отчётом")
        job = self._items[job_id].transition(status, at=at)
        self._items[job_id] = job
        return job

    def complete(self, job_id: str, report: AnalysisReport) -> AnalysisJob:
        original = self._items[job_id]
        if (report.submission_id, report.submission_hash, report.analyzer_id, report.config_hash) != (
            original.submission_id, original.submission_hash, original.analyzer_id, original.config_hash,
        ):
            raise ValueError("Отчёт не соответствует заданию")
        job = original.transition(JobStatus.SUCCEEDED)
        self._reports[job_id] = report
        self._items[job_id] = job
        return job

    def fail(self, job_id: str, status: JobStatus, error: JobError) -> AnalysisJob:
        if status not in (JobStatus.FAILED, JobStatus.TIMED_OUT):
            raise ValueError("Ошибка требует статуса failed или timed_out")
        job = self._items[job_id].transition(status)
        self._errors[job_id] = error
        self._items[job_id] = job
        return job

    def get_report(self, job_id: str) -> AnalysisReport | None:
        return self._reports.get(job_id)

    def get_error(self, job_id: str) -> JobError | None:
        return self._errors.get(job_id)