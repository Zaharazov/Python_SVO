import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, TimeoutError as PoolTimeoutError

from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.jobs.failures import FailureKind, TransientAnalysisFailure, classify_failure

@pytest.mark.parametrize("error,code", [
    (SubmissionError(ErrorCode.INVALID_JSON, "", "bad JSON"), "invalid_json"),
    (SubmissionError(ErrorCode.SCHEMA_ERROR, "code", "bad schema"), "schema_error"),
    (SubmissionError(ErrorCode.CONFLICT, "id", "conflict"), "conflict"),
    (AnalysisFailure("invalid report"), "analysis_error"),
    (SyntaxError("invalid Python"), "invalid_source"),
    (ValueError("invalid payload"), "invalid_data"),
    (TypeError("invalid type"), "invalid_data"),
    (TimeoutError("outcome is unknown"), "operation_timeout"),
    (RuntimeError("unexpected"), "unexpected_error"),
])
def test_permanent_failures_are_not_retryable(error: Exception, code: str) -> None:
    failure = classify_failure(error)
    assert failure.kind == FailureKind.PERMANENT
    assert failure.code == code

@pytest.mark.parametrize("error,code", [
    (TransientAnalysisFailure("temporarily unavailable"), "dependency_unavailable"),
    (ConnectionRefusedError("offline"), "dependency_unavailable"),
    (ConnectionResetError("disconnected"), "dependency_unavailable"),
    (PoolTimeoutError("pool exhausted"), "database_busy"),
])
def test_transient_failures_are_retryable(error: Exception, code: str) -> None:
    failure = classify_failure(error)
    assert failure.kind == FailureKind.TRANSIENT
    assert failure.code == code

class DriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("driver failure")
        self.sqlstate = sqlstate

@pytest.mark.parametrize("sqlstate", ["08003", "08006", "40001", "40P01", "53300", "57P03"])
def test_known_temporary_database_failures_are_retryable(sqlstate: str) -> None:
    error = OperationalError(None, None, DriverError(sqlstate))
    assert classify_failure(error).kind == FailureKind.TRANSIENT

@pytest.mark.parametrize("sqlstate", ["23505", "23503", "42601", "28P01", "42501"])
@pytest.mark.parametrize("invalidated", [False, True])
def test_database_constraints_schema_and_credentials_are_not_retried(sqlstate: str, invalidated: bool) -> None:
    error = IntegrityError(None, None, DriverError(sqlstate), connection_invalidated=invalidated)
    assert classify_failure(error).kind == FailureKind.PERMANENT

def test_invalidated_connection_is_transient_without_sqlstate() -> None:
    error = DBAPIError(None, None, Exception("disconnected"), connection_invalidated=True)
    assert classify_failure(error).kind == FailureKind.TRANSIENT

def test_unknown_database_error_is_not_assumed_transient() -> None:
    error = OperationalError(None, None, Exception("unknown"))
    assert classify_failure(error).kind == FailureKind.PERMANENT

def test_failure_metadata_does_not_contain_original_message() -> None:
    failure = classify_failure(TransientAnalysisFailure("private-token private-source"))
    assert "private" not in repr(failure)