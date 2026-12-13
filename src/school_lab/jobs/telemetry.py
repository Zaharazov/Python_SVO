import json
import logging
import re
import sys
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from uuid import uuid4

from .models import JobStatus

LOGGER_NAME = "school_lab.jobs"
correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

def current_correlation_id() -> str:
    return correlation_id.get() or str(uuid4())

@dataclass(frozen=True, slots=True)
class JobEvent:
    event: str
    correlation_id: str | None
    job_id: str | None
    attempt_no: int
    status: JobStatus | None
    duration_ms: float | None
    error_code: str | None
    analyzer_version: str | None

@dataclass(frozen=True, slots=True)
class JobSummary:
    jobs_by_status: dict[str, int]
    duration_ms: float
    retries: int
    analysis_retries: int
    save_retries: int
    scope: str = "jobs_created_in_current_process"

class JobJournal:
    def __init__(self, logger: logging.Logger | None = None) -> None:
        if logger is None:
            logger = logging.getLogger(LOGGER_NAME)
            if not logger.handlers:
                handler = logging.StreamHandler(sys.__stderr__)
                handler.setFormatter(logging.Formatter("%(message)s"))
                logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        self.logger = logger

    def write(self, event: JobEvent) -> None:
        payload = asdict(event)
        version = event.analyzer_version
        if version is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}", version):
            payload["analyzer_version"] = None
        self.logger.info(json.dumps(payload, ensure_ascii=False, allow_nan=False))

    def summary(self, value: JobSummary) -> None:
        payload = asdict(JobEvent("summary", None, None, 0, None, None, None, None))
        payload["summary"] = asdict(value)
        self.logger.info(json.dumps(payload, ensure_ascii=False, allow_nan=False))