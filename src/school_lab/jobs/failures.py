from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeoutError

from ..errors import AnalysisFailure, SubmissionError

class FailureKind(StrEnum):
    PERMANENT = "permanent"
    TRANSIENT = "transient"

@dataclass(frozen=True, slots=True)
class Failure:
    kind: FailureKind
    code: str

class TransientAnalysisFailure(AnalysisFailure):
    pass

class JobExecutionError(RuntimeError):
    def __init__(self, job_id: str, code: str) -> None:
        super().__init__(f"job_id={job_id}; error_code={code}")
        self.job_id = job_id
        self.code = code

def safe_execution_errors(error: Exception, job_id: str) -> list[Exception]:
    if isinstance(error, ExceptionGroup):
        return [safe for child in error.exceptions for safe in safe_execution_errors(child, job_id)]
    if isinstance(error, JobExecutionError):
        return [JobExecutionError(error.job_id, error.code)]
    return [JobExecutionError(job_id, classify_failure(error).code)]

def classify_failure(error: Exception) -> Failure:
    if isinstance(error, SubmissionError):
        return Failure(FailureKind.PERMANENT, error.code.value)
    if isinstance(error, TransientAnalysisFailure):
        return Failure(FailureKind.TRANSIENT, "dependency_unavailable")
    if isinstance(error, AnalysisFailure):
        return Failure(FailureKind.PERMANENT, "analysis_error")
    if isinstance(error, SyntaxError):
        return Failure(FailureKind.PERMANENT, "invalid_source")
    if isinstance(error, (ValueError, TypeError)):
        return Failure(FailureKind.PERMANENT, "invalid_data")
    if isinstance(error, PoolTimeoutError):
        return Failure(FailureKind.TRANSIENT, "database_busy")
    if isinstance(error, DBAPIError):
        sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
        temporary = isinstance(sqlstate, str) and (
            sqlstate.startswith("08") or sqlstate in {"40001", "40P01", "53300", "57P03"}
        )
        if temporary or (not sqlstate and error.connection_invalidated):
            return Failure(FailureKind.TRANSIENT, "database_unavailable")
        return Failure(FailureKind.PERMANENT, "database_error")
    if isinstance(error, ConnectionError):
        return Failure(FailureKind.TRANSIENT, "dependency_unavailable")
    if isinstance(error, TimeoutError):
        return Failure(FailureKind.PERMANENT, "operation_timeout")
    return Failure(FailureKind.PERMANENT, "unexpected_error")