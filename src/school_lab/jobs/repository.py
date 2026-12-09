from datetime import datetime
from typing import Protocol

from .models import AnalysisJob, JobStatus

class JobRepository(Protocol):
    def get(self, job_id: str) -> AnalysisJob | None: ...

    def add(self, job: AnalysisJob) -> None: ...

    def transition(self, job_id: str, status: JobStatus, *, at: datetime | None = None) -> AnalysisJob: ...

class InMemoryJobRepository:
    def __init__(self) -> None:
        self._items: dict[str, AnalysisJob] = {}

    def get(self, job_id: str) -> AnalysisJob | None:
        return self._items.get(job_id)

    def add(self, job: AnalysisJob) -> None:
        if job.job_id in self._items:
            raise ValueError("Идентификатор задания уже сохранён")
        self._items[job.job_id] = job

    def transition(self, job_id: str, status: JobStatus, *, at: datetime | None = None) -> AnalysisJob:
        job = self._items[job_id].transition(status, at=at)
        self._items[job_id] = job
        return job