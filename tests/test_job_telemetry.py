import io
import json
import logging

import pytest

from school_lab.jobs.models import JobStatus
from school_lab.jobs.telemetry import JobEvent, JobJournal, JobSummary

FIELDS = {"event", "correlation_id", "job_id", "attempt_no", "status", "duration_ms", "error_code", "analyzer_version"}

def journal_output():
    stream = io.StringIO()
    logger = logging.Logger("isolated jobs", level=logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    return JobJournal(logger), stream

def test_job_event_is_json_with_required_diagnostic_fields() -> None:
    journal, stream = journal_output()
    journal.write(JobEvent("attempt_failed", "correlation", "job", 2, JobStatus.RUNNING,
                           12.5, "dependency_unavailable", "v1.0+local"))
    event = json.loads(stream.getvalue())
    assert set(event) == FIELDS
    assert event["attempt_no"] == 2 and event["status"] == "running"
    assert event["duration_ms"] == 12.5 and event["analyzer_version"] == "v1.0+local"

def test_summary_explicitly_defines_scope_and_separates_retry_kinds() -> None:
    journal, stream = journal_output()
    counts = {status.value: int(status == JobStatus.SUCCEEDED) for status in JobStatus}
    journal.summary(JobSummary(counts, 25.5, 3, 2, 1))
    record = json.loads(stream.getvalue())
    assert FIELDS <= record.keys()
    assert record["event"] == "summary"
    assert record["summary"] == {
        "jobs_by_status": counts, "duration_ms": 25.5, "retries": 3,
        "analysis_retries": 2, "save_retries": 1, "scope": "jobs_created_in_current_process",
    }

@pytest.mark.parametrize("version", ["print('PRIVATE_CODE')", "1.0\nPRIVATE_TOKEN", "1." + "PRIVATE_PASSWORD" * 10])
def test_invalid_version_metadata_does_not_leak_arbitrary_text(version) -> None:
    journal, stream = journal_output()
    journal.write(JobEvent("job_finished", "correlation", "job", 1, JobStatus.FAILED, 0, "analysis_error", version))
    record = json.loads(stream.getvalue())
    assert record["analyzer_version"] is None
    assert "PRIVATE" not in stream.getvalue()