import asyncio

import pytest

from school_lab.jobs.app import build_job_application
from school_lab.jobs.models import JobStatus
from school_lab.models import AnalysisContext

def test_job_application_accepts_submission_and_returns_report(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        async with build_job_application() as app:
            accepted = app.application.adapter.accept_payload(raw)
            job = app.service.submit(accepted.submission.submission_id, "length", context)
            assert (await asyncio.wait_for(app.executor.wait(job.job_id), 2)).status == JobStatus.SUCCEEDED
            report = app.service.get_report(job.job_id)
            assert report.submission_hash == job.submission_hash
            assert report.config_hash == job.config_hash
        with pytest.raises(RuntimeError):
            app.service.submit(accepted.submission.submission_id, "length", context)

    asyncio.run(scenario())

def test_application_exit_cancels_pending_job_even_on_body_error(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        with pytest.raises(ValueError, match="body error"):
            async with build_job_application() as app:
                app.application.adapter.accept_payload(raw)
                job = app.service.submit("sub-100", "length", context)
                raise ValueError("body error")
        assert app.service.get(job.job_id).status == JobStatus.CANCELLED
        assert app.service.get_report(job.job_id) is None
        await app.executor.join()

    asyncio.run(scenario())

def test_job_applications_have_independent_memory_state(raw: dict, context: AnalysisContext) -> None:
    async def scenario() -> None:
        async with build_job_application() as first, build_job_application() as second:
            first.application.adapter.accept_payload(raw)
            job = first.service.submit("sub-100", "template", context)
            await asyncio.wait_for(first.executor.wait(job.job_id), 2)
            assert second.application.repository.get("sub-100") is None
            with pytest.raises(KeyError):
                second.service.get(job.job_id)

    asyncio.run(scenario())