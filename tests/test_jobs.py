from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta

import pytest

from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.repository import InMemoryJobRepository, JobRepository
from school_lab.models import AnalysisReport

CREATED = datetime(2026, 12, 9, 12, tzinfo=UTC)
STARTED = CREATED + timedelta(seconds=1)
FINISHED = STARTED + timedelta(seconds=1)
TERMINAL = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT)

@pytest.fixture
def job() -> AnalysisJob:
    return AnalysisJob("job-1", "submission-1", "source-hash", "length", "config-hash", created_at=CREATED)

def test_new_job_has_pending_status_and_aware_creation_time() -> None:
    job = AnalysisJob("job-1", "submission-1", "source-hash", "length", "config-hash")
    assert job.status == JobStatus.PENDING and job.attempt_no == 1
    assert job.created_at.utcoffset() == timedelta(0)
    assert job.started_at is None and job.finished_at is None

@pytest.mark.parametrize("status", TERMINAL)
def test_running_job_can_finish_without_changing_original_or_identity(job: AnalysisJob, status: JobStatus) -> None:
    running = job.transition(JobStatus.RUNNING, at=STARTED)
    finished = running.transition(status, at=FINISHED)
    assert finished == replace(job, status=status, started_at=STARTED, finished_at=FINISHED)
    assert running.status == JobStatus.RUNNING and running.finished_at is None
    assert job.status == JobStatus.PENDING and job.started_at is None
    with pytest.raises(FrozenInstanceError):
        finished.status = JobStatus.PENDING

def test_pending_job_can_be_cancelled_without_starting(job: AnalysisJob) -> None:
    cancelled = job.transition(JobStatus.CANCELLED, at=FINISHED)
    assert cancelled.status == JobStatus.CANCELLED
    assert cancelled.started_at is None and cancelled.finished_at == FINISHED

@pytest.mark.parametrize("status", (JobStatus.PENDING, JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.TIMED_OUT))
def test_pending_job_rejects_completion_or_repeat_transition(job: AnalysisJob, status: JobStatus) -> None:
    with pytest.raises(ValueError):
        job.transition(status, at=FINISHED)

@pytest.mark.parametrize("status", TERMINAL)
def test_finished_job_cannot_change_status(job: AnalysisJob, status: JobStatus) -> None:
    finished = job.transition(JobStatus.RUNNING, at=STARTED).transition(status, at=FINISHED)
    for next_status in JobStatus:
        with pytest.raises(ValueError):
            finished.transition(next_status, at=FINISHED)

@pytest.mark.parametrize("changes", [
    {"job_id": " "}, {"submission_id": ""}, {"submission_hash": ""},
    {"analyzer_id": ""}, {"config_hash": ""}, {"attempt_no": 0}, {"attempt_no": True},
    {"created_at": datetime(2026, 12, 9)}, {"status": "pending"},
    {"status": JobStatus.RUNNING}, {"finished_at": FINISHED},
    {"status": JobStatus.SUCCEEDED, "finished_at": FINISHED},
])
def test_invalid_job_metadata_is_rejected(job: AnalysisJob, changes: dict) -> None:
    with pytest.raises(ValueError):
        replace(job, **changes)

def test_transitions_reject_naive_and_backwards_time(job: AnalysisJob) -> None:
    with pytest.raises(ValueError):
        job.transition(JobStatus.RUNNING, at=CREATED - timedelta(seconds=1))
    with pytest.raises(ValueError):
        job.transition(JobStatus.RUNNING, at=STARTED.replace(tzinfo=None))
    running = job.transition(JobStatus.RUNNING, at=STARTED)
    with pytest.raises(ValueError):
        running.transition(JobStatus.SUCCEEDED, at=CREATED)

def test_repository_stores_job_and_updates_snapshot(job: AnalysisJob) -> None:
    repository: JobRepository = InMemoryJobRepository()
    assert repository.get(job.job_id) is None
    repository.add(job)
    running = repository.transition(job.job_id, JobStatus.RUNNING, at=STARTED)
    assert repository.get(job.job_id) == running
    assert job.status == JobStatus.PENDING
    report = AnalysisReport("report-1", job.submission_id, job.submission_hash, job.analyzer_id, "1.0",
                            job.config_hash, (), FINISHED.isoformat(), False)
    with pytest.raises(ValueError, match="complete"):
        repository.transition(job.job_id, JobStatus.SUCCEEDED, at=FINISHED)
    assert repository.get(job.job_id) == running
    assert repository.get_report(job.job_id) is None
    finished = repository.complete(job.job_id, report)
    assert repository.get(job.job_id) == finished
    assert repository.get_report(job.job_id) == report

def test_conflicting_job_does_not_replace_original(job: AnalysisJob) -> None:
    repository = InMemoryJobRepository()
    repository.add(job)
    for duplicate in (job, replace(job, submission_hash="different")):
        with pytest.raises(ValueError):
            repository.add(duplicate)
        assert repository.get(job.job_id) == job

def test_failed_transition_keeps_saved_state(job: AnalysisJob) -> None:
    repository = InMemoryJobRepository()
    repository.add(job)
    with pytest.raises(ValueError):
        repository.transition(job.job_id, JobStatus.SUCCEEDED, at=FINISHED)
    assert repository.get(job.job_id) == job
    with pytest.raises(KeyError):
        repository.transition("missing", JobStatus.RUNNING, at=STARTED)
    assert repository.get("missing") is None

def test_repository_instances_do_not_share_jobs(job: AnalysisJob) -> None:
    first, second = InMemoryJobRepository(), InMemoryJobRepository()
    first.add(job)
    assert second.get(job.job_id) is None

def test_repository_cannot_insert_finished_job_without_report(job: AnalysisJob) -> None:
    repository = InMemoryJobRepository()
    finished = job.transition(JobStatus.RUNNING, at=STARTED).transition(JobStatus.SUCCEEDED, at=FINISHED)
    with pytest.raises(ValueError):
        repository.add(finished)
    assert repository.get(job.job_id) is None