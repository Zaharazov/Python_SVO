from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum

class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

_TRANSITIONS = {
    JobStatus.PENDING: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.RUNNING: frozenset({
        JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT,
    }),
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
    JobStatus.TIMED_OUT: frozenset(),
}

@dataclass(frozen=True, slots=True)
class AnalysisJob:
    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: JobStatus = JobStatus.PENDING
    attempt_no: int = 1
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def __post_init__(self) -> None:
        for value in (
            self.job_id, self.submission_id, self.submission_hash, self.analyzer_id, self.config_hash,
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Идентификаторы и хеши задания должны быть непустыми строками")
        if not isinstance(self.status, JobStatus):
            raise ValueError("Ожидается JobStatus")
        if type(self.attempt_no) is not int or self.attempt_no < 1:
            raise ValueError("Номер попытки должен быть положительным целым числом")
        previous = None
        for timestamp in (self.created_at, self.started_at, self.finished_at):
            if timestamp is None:
                continue
            if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
                raise ValueError("Время задания должно содержать часовой пояс")
            if previous is not None and timestamp < previous:
                raise ValueError("Временные отметки задания идут в обратном порядке")
            previous = timestamp
        if self.created_at is None:
            raise ValueError("Время создания обязательно")
        if self.status == JobStatus.PENDING:
            valid = self.started_at is None and self.finished_at is None
        elif self.status == JobStatus.RUNNING:
            valid = self.started_at is not None and self.finished_at is None
        elif self.status == JobStatus.CANCELLED:
            valid = self.finished_at is not None
        else:
            valid = self.started_at is not None and self.finished_at is not None
        if not valid:
            raise ValueError("Временные отметки не соответствуют статусу задания")

    def transition(self, status: JobStatus, *, at: datetime | None = None) -> "AnalysisJob":
        if not isinstance(status, JobStatus) or status not in _TRANSITIONS[self.status]:
            raise ValueError(f"Недопустимый переход задания: {self.status} -> {status}")
        timestamp = datetime.now(UTC) if at is None else at
        if status == JobStatus.RUNNING:
            return replace(self, status=status, started_at=timestamp)
        return replace(self, status=status, finished_at=timestamp)

@dataclass(frozen=True, slots=True)
class AnalysisAttempt:
    job_id: str
    attempt_no: int
    status: JobStatus
    started_at: datetime
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None