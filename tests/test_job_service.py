import asyncio
from dataclasses import replace

import pytest

from job_helpers import ControlledJobAdapter
from school_lab.analyzers import LengthAnalyzer
from school_lab.app import build_application
from school_lab.errors import AnalysisFailure
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.adapters import ThreadedAnalysisAdapter
from school_lab.jobs.executor import JobExecutor, QueueFullError
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.repository import InMemoryJobRepository, JobError
from school_lab.jobs.service import JobService
from school_lab.models import AnalysisContext
from school_lab.registry import AnalyzerRegistry

def test_service_submits_polls_and_returns_report(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        app = build_application()
        app.adapter.accept_payload(raw)
        registry = AnalyzerRegistry()
        registry.register("length", LengthAnalyzer)
        adapter = ThreadedAnalysisAdapter(app.analysis_service, max_workers=1)
        async with JobExecutor(InMemoryJobRepository(), adapter, concurrency_limit=1, queue_limit=1, job_timeout=5) as executor:
            service = JobService(app.repository, registry, executor)
            original = app.repository.get("sub-100")
            job = service.submit("sub-100", "length", context)
            assert service.get(job.job_id).status == JobStatus.PENDING
            assert job.submission_hash == submission_hash(original)
            assert job.config_hash == stable_hash(context.config_payload())
            assert service.get_report(job.job_id) is None
            assert (await asyncio.wait_for(executor.wait(job.job_id), 2)).status == JobStatus.SUCCEEDED
            assert service.get_report(job.job_id).submission_id == "sub-100"
            assert service.get_error(job.job_id) is None
            assert app.repository.get("sub-100") == original
            assert service.cancel(job.job_id).status == JobStatus.SUCCEEDED
            for method in (service.get, service.get_report, service.get_error, service.cancel):
                with pytest.raises(KeyError):
                    method("missing")

    asyncio.run(scenario())

def test_service_queue_rejection_preserves_submission_and_other_results(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        app = build_application()
        app.adapter.accept_payload(raw)
        registry = AnalyzerRegistry()
        registry.register("length", LengthAnalyzer)
        report = app.analysis_service.run("sub-100", "length", context)
        adapter = ControlledJobAdapter(report)
        async with JobExecutor(InMemoryJobRepository(), adapter, concurrency_limit=1, queue_limit=1, job_timeout=5) as executor:
            service = JobService(app.repository, registry, executor)
            original = app.repository.get("sub-100")
            first = service.submit("sub-100", "length", context)
            second = service.submit("sub-100", "length", context)
            assert first.job_id != second.job_id
            with pytest.raises(QueueFullError):
                service.submit("sub-100", "length", context)
            assert app.repository.get("sub-100") == original
            assert service.cancel(second.job_id).status == JobStatus.CANCELLED
            adapter.release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert service.get_report(first.job_id) == report
            assert service.get_report(second.job_id) is None

    asyncio.run(scenario())

def test_service_rejects_invalid_requests_before_enqueue(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        app = build_application()
        app.adapter.accept_payload(raw)
        registry = AnalyzerRegistry()
        registry.register("length", LengthAnalyzer)
        adapter = ControlledJobAdapter(app.analysis_service.run("sub-100", "length", context))
        async with JobExecutor(InMemoryJobRepository(), adapter, concurrency_limit=1, queue_limit=0, job_timeout=5) as executor:
            service = JobService(app.repository, registry, executor)
            for submission_id, name, ctx in [
                ("missing", "length", context), ("sub-100", "missing", context),
                ("sub-100", "length", replace(context, assignment=replace(context.assignment, assignment_id="other"))),
            ]:
                with pytest.raises(AnalysisFailure):
                    service.submit(submission_id, name, ctx)
            adapter.release.set()
            job = service.submit("sub-100", "length", context)
            assert (await asyncio.wait_for(executor.wait(job.job_id), 2)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_repository_validates_result_before_finishing_job(raw: dict, context: AnalysisContext) -> None:
    app = build_application()
    app.adapter.accept_payload(raw)
    report = app.analysis_service.run("sub-100", "length", context)
    repository = InMemoryJobRepository()
    job = AnalysisJob("job", report.submission_id, report.submission_hash, report.analyzer_id, report.config_hash)
    repository.add(job)
    repository.transition(job.job_id, JobStatus.RUNNING)
    for invalid in [replace(report, submission_hash="wrong"), replace(report, analyzer_id="wrong")]:
        with pytest.raises(ValueError):
            repository.complete(job.job_id, invalid)
        assert repository.get(job.job_id).status == JobStatus.RUNNING
        assert repository.get_report(job.job_id) is None
    repository.complete(job.job_id, report)
    with pytest.raises(ValueError):
        repository.fail(job.job_id, JobStatus.FAILED, JobError("adapter_error", "late"))
    assert repository.get(job.job_id).status == JobStatus.SUCCEEDED
    assert repository.get_report(job.job_id) == report
    assert repository.get_error(job.job_id) is None