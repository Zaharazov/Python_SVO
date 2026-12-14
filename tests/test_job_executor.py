import asyncio
import threading
from dataclasses import replace

import pytest

from job_helpers import ControlledJobAdapter
from school_lab.analysis_service import AnalysisService
from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.adapters import ThreadedAnalysisAdapter
from school_lab.jobs.executor import JobExecutor, QueueFullError
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.repository import InMemoryJobRepository
from school_lab.models import AnalysisContext, Submission, AnalysisReport
from school_lab.parser import parse_submission

@pytest.fixture
def requests(raw: dict, context: AnalysisContext) -> list[tuple[AnalysisJob, Submission, AnalysisReport]]:
    result = []
    for i in range(20):
        submission = parse_submission({**raw, "submission_id": f"sub-{i}"})
        report = LengthAnalyzer().analyze(submission, context)
        job = AnalysisJob(f"job-{i}", submission.submission_id, submission_hash(submission), "length",
                          stable_hash(context.config_payload()))
        result.append((job, submission, report))
    return result

def adapter_for(requests: list) -> ControlledJobAdapter:
    return ControlledJobAdapter(requests[0][2], reports={s.submission_id: r for _, s, r in requests})

def test_twenty_jobs_respect_limit_three_and_preserve_all_results(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        async with JobExecutor(repository, adapter, concurrency_limit=3, queue_limit=17, job_timeout=5) as executor:
            for job, submission, _ in requests:
                executor.enqueue(job, submission, context)
            await asyncio.wait_for(adapter.wait_started(3), 2)
            assert adapter.active == adapter.peak_active == 3
            assert len(adapter.started) == 3
            adapter.release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert len(adapter.started) == adapter.finished == 20
            assert adapter.active == 0 and adapter.peak_active == 3
            for job, _, report in requests:
                assert repository.get(job.job_id).status == JobStatus.SUCCEEDED
                assert repository.get_report(job.job_id) == report
                assert repository.get_error(job.job_id) is None

    asyncio.run(scenario())

def test_queue_rejection_and_pending_cancellation_release_capacity(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=1, job_timeout=5) as executor:
            for job, submission, _ in requests[:2]:
                executor.enqueue(job, submission, context)
            job, submission, _ = requests[2]
            with pytest.raises(QueueFullError):
                executor.enqueue(job, submission, context)
            assert repository.get(job.job_id) is None
            cancelled = executor.cancel(requests[1][0].job_id)
            assert cancelled.status == JobStatus.CANCELLED and cancelled.started_at is None
            executor.enqueue(job, submission, context)
            adapter.release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert adapter.started == [requests[0][1].submission_id, submission.submission_id]

    asyncio.run(scenario())

def test_cancel_before_task_starts_does_not_leave_occupied_slot(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=0, job_timeout=5) as executor:
            job, submission, _ = requests[0]
            executor.enqueue(job, submission, context)
            executor.cancel(job.job_id)
            cancelled = await asyncio.wait_for(executor.wait(job.job_id), 2)
            assert cancelled.status == JobStatus.CANCELLED and cancelled.started_at is None
            assert adapter.started == []
            job, submission, _ = requests[1]
            executor.enqueue(job, submission, context)
            adapter.release.set()
            assert (await asyncio.wait_for(executor.wait(job.job_id), 2)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_timeout_stops_hanging_adapter(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        adapter.hangs.add(requests[0][1].submission_id)
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=0, job_timeout=0.01) as executor:
            job, submission, _ = requests[0]
            executor.enqueue(job, submission, context)
            result = await asyncio.wait_for(executor.wait(job.job_id), 2)
            assert result.status == JobStatus.TIMED_OUT
            assert result.started_at is not None and result.finished_at is not None
            assert repository.get_error(job.job_id).code == "timeout"
            assert repository.get_report(job.job_id) is None
            assert adapter.active == 0 and adapter.finished == 1

    asyncio.run(scenario())

def test_collect_errors_keeps_success_and_cancelled_job(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        adapter.errors.add(requests[0][1].submission_id)
        adapter.hangs.add(requests[1][1].submission_id)
        async with JobExecutor(repository, adapter, concurrency_limit=3, queue_limit=0, job_timeout=5) as executor:
            for job, submission, _ in requests[:3]:
                executor.enqueue(job, submission, context)
            await asyncio.wait_for(adapter.wait_started(3), 2)
            executor.cancel(requests[1][0].job_id)
            adapter.release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert repository.get(requests[0][0].job_id).status == JobStatus.FAILED
            assert repository.get_error(requests[0][0].job_id).code == "adapter_error"
            assert repository.get(requests[1][0].job_id).status == JobStatus.CANCELLED
            assert repository.get_report(requests[2][0].job_id) == requests[2][2]
            assert adapter.active == 0

    asyncio.run(scenario())

def test_invalid_report_is_not_saved(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        job, submission, report = requests[0]
        adapter.reports[submission.submission_id] = replace(report, submission_hash="wrong")
        adapter.release.set()
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=0, job_timeout=5) as executor:
            executor.enqueue(job, submission, context)
            result = await asyncio.wait_for(executor.wait(job.job_id), 2)
            assert result.status == JobStatus.FAILED
            assert repository.get_error(job.job_id).code == "invalid_report"
            assert repository.get_report(job.job_id) is None

    asyncio.run(scenario())

def test_adapter_timeout_is_distinct_from_job_deadline(requests: list, context: AnalysisContext) -> None:
    class TimeoutAdapter(ControlledJobAdapter):
        async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
            raise TimeoutError()

    async def scenario() -> None:
        repository = InMemoryJobRepository()
        async with JobExecutor(repository, TimeoutAdapter(requests[0][2]), concurrency_limit=1,
                               queue_limit=0, job_timeout=5) as executor:
            job, submission, _ = requests[0]
            executor.enqueue(job, submission, context)
            assert (await asyncio.wait_for(executor.wait(job.job_id), 2)).status == JobStatus.FAILED
            error = repository.get_error(job.job_id)
            assert error.code == "adapter_error" and error.message == "TimeoutError"

    asyncio.run(scenario())

def test_cancelled_poll_does_not_cancel_analysis(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=0, job_timeout=5) as executor:
            job, submission, report = requests[0]
            executor.enqueue(job, submission, context)
            await asyncio.wait_for(adapter.wait_started(1), 2)
            poll = asyncio.create_task(executor.wait(job.job_id))
            await asyncio.sleep(0)
            poll.cancel()
            with pytest.raises(asyncio.CancelledError):
                await poll
            assert repository.get(job.job_id).status == JobStatus.RUNNING
            adapter.release.set()
            assert (await asyncio.wait_for(executor.wait(job.job_id), 2)).status == JobStatus.SUCCEEDED
            assert repository.get_report(job.job_id) == report

    asyncio.run(scenario())

def test_close_cancels_running_and_waiting_jobs_and_rejects_enqueue(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        repository = InMemoryJobRepository()
        adapter = adapter_for(requests)
        executor = JobExecutor(repository, adapter, concurrency_limit=3, queue_limit=17, job_timeout=5)
        for job, submission, _ in requests:
            executor.enqueue(job, submission, context)
        await asyncio.wait_for(adapter.wait_started(3), 2)
        await asyncio.wait_for(executor.aclose(), 2)
        await executor.aclose()
        await executor.join()
        assert adapter.active == 0 and adapter.finished == 3
        for job, _, _ in requests:
            assert (await executor.wait(job.job_id)).status == JobStatus.CANCELLED
        with pytest.raises(RuntimeError):
            executor.enqueue(requests[0][0], requests[0][1], context)

    asyncio.run(scenario())

def test_close_prevents_pending_fast_jobs_from_starting(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        class ImmediateAdapter(ControlledJobAdapter):
            async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
                self.started.append(submission_id)
                return self.reports[submission_id]

        repository = InMemoryJobRepository()
        adapter = ImmediateAdapter(requests[0][2], reports={s.submission_id: r for _, s, r in requests})
        executor = JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=1, job_timeout=5)
        for job, submission, _ in requests[:2]:
            executor.enqueue(job, submission, context)
        await executor.aclose()
        await executor.join()
        assert adapter.started == []
        for job, _, _ in requests[:2]:
            cancelled = await executor.wait(job.job_id)
            assert cancelled.status == JobStatus.CANCELLED
            assert cancelled.started_at is None
            assert repository.get_report(job.job_id) is None

    asyncio.run(scenario())


def test_cancelled_close_waits_for_adapter_cleanup(requests: list, context: AnalysisContext) -> None:
    async def scenario() -> None:
        adapter = adapter_for(requests)
        adapter.cleanup_release = asyncio.Event()
        executor = JobExecutor(InMemoryJobRepository(), adapter, concurrency_limit=1, queue_limit=0, job_timeout=5)
        job, submission, _ = requests[0]
        executor.enqueue(job, submission, context)
        await asyncio.wait_for(adapter.wait_started(1), 2)
        close = asyncio.create_task(executor.aclose())
        try:
            await asyncio.wait_for(adapter.cancel_started.wait(), 2)
            close.cancel()
            await asyncio.sleep(0)
            assert not close.done() and adapter.active == 1
        finally:
            adapter.cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await close
        assert adapter.active == 0
        assert (await executor.wait(job.job_id)).status == JobStatus.CANCELLED

    asyncio.run(scenario())

@pytest.mark.parametrize("termination", ["cancel", "timeout"])
@pytest.mark.parametrize("late_error", [False, True])
def test_thread_status_changes_before_slot_is_released(
    requests: list, context: AnalysisContext, termination: str, late_error: bool,
) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        expired = asyncio.Event()
        calls = []

        class ObservedRepository(InMemoryJobRepository):
            def fail(self, job_id, status, error):
                job = super().fail(job_id, status, error)
                if status == JobStatus.TIMED_OUT:
                    expired.set()
                return job

        class BlockingService(AnalysisService):
            def __init__(self) -> None:
                pass

            def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
                calls.append(submission_id)
                loop.call_soon_threadsafe(started.set)
                if not release.wait(5):
                    raise TimeoutError("Тест не освободил поток")
                if late_error and submission_id == requests[0][1].submission_id:
                    raise AnalysisFailure("Поздняя ошибка потока")
                return next(r for _, s, r in requests if s.submission_id == submission_id)

        repository = ObservedRepository()
        adapter = ThreadedAnalysisAdapter(BlockingService(), max_workers=2)
        timeout = 0.1 if termination == "timeout" else 5
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=1, job_timeout=timeout) as executor:
            for job, submission, _ in requests[:2]:
                executor.enqueue(job, submission, context)
            try:
                await asyncio.wait_for(started.wait(), 2)
                identifier = requests[0][0].job_id
                if termination == "cancel":
                    assert executor.cancel(identifier).status == JobStatus.CANCELLED
                else:
                    await asyncio.wait_for(expired.wait(), 2)
                await asyncio.sleep(0)
                terminal = repository.get(identifier)
                terminal_error = repository.get_error(identifier)
                expected = JobStatus.CANCELLED if termination == "cancel" else JobStatus.TIMED_OUT
                assert terminal.status == expected and terminal.finished_at is not None
                assert executor.cancel(identifier) == terminal
                if termination == "timeout":
                    assert repository.get_error(identifier).code == "timeout"
                assert repository.get_report(identifier) is None
                assert len(calls) == 1
                assert repository.get(requests[1][0].job_id).status == JobStatus.PENDING
                with pytest.raises(QueueFullError):
                    executor.enqueue(requests[2][0], requests[2][1], context)
                draining = asyncio.create_task(executor.join())
                await asyncio.sleep(0)
                assert not draining.done()
            finally:
                release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert repository.get(requests[0][0].job_id) == terminal
            assert repository.get_error(requests[0][0].job_id) == terminal_error
            assert repository.get_report(requests[0][0].job_id) is None
            assert repository.get(requests[1][0].job_id).status == JobStatus.SUCCEEDED
        with pytest.raises(RuntimeError):
            await adapter.run(requests[0][1].submission_id, "length", context)

    asyncio.run(scenario())


@pytest.mark.parametrize("late_error", [False, True])
def test_late_async_result_cannot_overwrite_cancelled_status(
    requests: list, context: AnalysisContext, late_error: bool,
) -> None:
    async def scenario() -> None:
        release = asyncio.Event()

        class LateAdapter(ControlledJobAdapter):
            async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
                try:
                    return await super().run(submission_id, analyzer_name, context)
                except asyncio.CancelledError:
                    self.cancel_started.set()
                    await release.wait()
                    if late_error:
                        raise AnalysisFailure("Поздняя ошибка адаптера")
                    return self.report

        repository = InMemoryJobRepository()
        adapter = LateAdapter(requests[0][2])
        async with JobExecutor(repository, adapter, concurrency_limit=1, queue_limit=0, job_timeout=5) as executor:
            job, submission, _ = requests[0]
            executor.enqueue(job, submission, context)
            try:
                await asyncio.wait_for(adapter.wait_started(1), 2)
                terminal = executor.cancel(job.job_id)
                assert terminal.status == JobStatus.CANCELLED
                await asyncio.wait_for(adapter.cancel_started.wait(), 2)
                with pytest.raises(QueueFullError):
                    executor.enqueue(requests[1][0], requests[1][1], context)
            finally:
                release.set()
            await asyncio.wait_for(executor.join(), 2)
            assert repository.get(job.job_id) == terminal
            assert repository.get_report(job.job_id) is None
            assert repository.get_error(job.job_id) is None

    asyncio.run(scenario())

@pytest.mark.parametrize("options", [
    {"concurrency_limit": 0}, {"concurrency_limit": True}, {"queue_limit": -1},
    {"queue_limit": False}, {"job_timeout": 0}, {"job_timeout": float("inf")},
])
def test_invalid_limits_are_rejected(requests: list, options: dict) -> None:
    config = {"concurrency_limit": 1, "queue_limit": 0, "job_timeout": 1}
    with pytest.raises(ValueError):
        JobExecutor(InMemoryJobRepository(), adapter_for(requests), **{**config, **options})