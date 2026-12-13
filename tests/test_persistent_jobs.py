import asyncio

import pytest

from job_helpers import ControlledJobAdapter
from school_lab.analyzers import LengthAnalyzer
from school_lab.hashing import stable_hash
from school_lab.jobs.executor import QueueFullError
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.persistent import PersistentJobService
from school_lab.jobs.repository import InMemoryJobRepository
from school_lab.jobs.requests import JobRequestResult
from school_lab.parser import parse_submission
from school_lab.registry import AnalyzerRegistry

class MemoryStorage:
    def __init__(self, report):
        self.store = InMemoryJobRepository()
        self.report = report
        self.keys = {}
        self.contexts = {}
        self.errors = {}
        self.recovered = False
        self.request_entered = asyncio.Event()
        self.request_release = asyncio.Event()
        self.request_release.set()
        self.fail_writes = False

    async def request(self, submission_id, analyzer_id, context, *, requested_by, idempotency_key, allow_create=True):
        self.request_entered.set()
        await self.request_release.wait()
        key = (requested_by, idempotency_key)
        if key in self.keys:
            return JobRequestResult(self.store.get(self.keys[key]), False)
        if not allow_create:
            raise QueueFullError("full")
        job = AnalysisJob(f"job-{len(self.keys)}", submission_id, self.report.submission_hash,
                          analyzer_id, stable_hash(context.config_payload()), attempt_no=len(self.keys) + 1)
        self.store.add(job)
        self.contexts[job.job_id] = context
        self.keys[key] = job.job_id
        return JobRequestResult(job, True)

    async def get(self, identifier):
        return self.store.get(identifier)

    async def start(self, identifier):
        job = self.store.get(identifier)
        return self.store.transition(identifier, JobStatus.RUNNING) if job.status == JobStatus.PENDING else job

    async def stop(self, identifier, status, error=None):
        job = self.store.get(identifier)
        if job is None:
            raise KeyError(identifier)
        if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
            job = self.store.transition(identifier, status)
            if error is not None:
                self.errors[identifier] = error
        return job

    async def complete_if_running(self, identifier, report):
        if self.fail_writes:
            raise RuntimeError("storage failure")
        job = self.store.get(identifier)
        return self.store.complete(identifier, report) if job.status == JobStatus.RUNNING else job

    async def record_execution_error(self, identifier, error):
        job = self.store.get(identifier)
        status = JobStatus.CANCELLED if job.status == JobStatus.PENDING else JobStatus.FAILED
        return await self.stop(identifier, status, error)

    async def get_context(self, identifier):
        return self.contexts[identifier]

    async def recover_interrupted(self):
        self.recovered = True

    async def get_report(self, identifier):
        return self.store.get_report(identifier)

    async def get_error(self, identifier):
        return self.errors.get(identifier)

def components(raw, context, *, concurrency=1, queue=1, timeout=5):
    report = LengthAnalyzer().analyze(parse_submission(raw), context)
    repository = MemoryStorage(report)
    adapter = ControlledJobAdapter(report)
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    service = PersistentJobService(repository, adapter, registry, concurrency_limit=concurrency,
                                   queue_limit=queue, job_timeout=timeout)
    return repository, adapter, service

async def submit(service, context, key):
    return await service.submit("sub-100", "length", context, requested_by="student", idempotency_key=key)

def test_persistent_scheduling_limit_and_repeat_while_full(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context, concurrency=3, queue=17)
        async with service:
            assert repository.recovered
            jobs = [await submit(service, context, str(i)) for i in range(20)]
            await asyncio.wait_for(adapter.wait_started(3), 2)
            assert adapter.peak_active == adapter.active == 3
            duplicate = await submit(service, context, "0")
            assert not duplicate.created and duplicate.job.job_id == jobs[0].job.job_id
            with pytest.raises(QueueFullError):
                await submit(service, context, "overflow")
            adapter.release.set()
            await asyncio.wait_for(service.join(), 2)
            assert adapter.finished == 20 and adapter.active == 0
            for result in jobs:
                assert (await service.get(result.job.job_id)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_persistent_cancel_and_timeout_keep_slot_during_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context, queue=0, timeout=0.01)
        adapter.mode = "hang"
        adapter.cleanup_release = asyncio.Event()
        async with service:
            result = await submit(service, context, "first")
            await asyncio.wait_for(adapter.cancel_started.wait(), 2)
            terminal = await service.get(result.job.job_id)
            assert terminal.status == JobStatus.TIMED_OUT
            assert (await service.get_error(result.job.job_id)).code == "timeout"
            assert (await service.cancel(result.job.job_id)) == terminal
            try:
                with pytest.raises(QueueFullError):
                    await submit(service, context, "second")
                assert adapter.active == 1
                assert await service.get_report(result.job.job_id) is None
            finally:
                adapter.cleanup_release.set()
            assert await asyncio.wait_for(service.wait(result.job.job_id), 2) == terminal

    asyncio.run(scenario())

def test_cancel_waiting_job_frees_queue_and_does_not_start_it(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context)
        async with service:
            first = await submit(service, context, "first")
            await asyncio.wait_for(adapter.wait_started(1), 2)
            pending = await submit(service, context, "pending")
            cancelled = await service.cancel(pending.job.job_id)
            assert cancelled.status == JobStatus.CANCELLED and cancelled.started_at is None
            third = await submit(service, context, "third")
            adapter.release.set()
            await asyncio.wait_for(service.join(), 2)
            assert adapter.finished == 2
            assert (await service.get(first.job.job_id)).status == JobStatus.SUCCEEDED
            assert (await service.get(third.job.job_id)).status == JobStatus.SUCCEEDED
            with pytest.raises(KeyError):
                await service.get("missing")

    asyncio.run(scenario())

def test_cancelled_submit_finishes_admission_before_propagating_cancellation(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        repository.request_release.clear()
        async with service:
            task = asyncio.create_task(submit(service, context, "key"))
            await asyncio.wait_for(repository.request_entered.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            repository.request_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(adapter.wait_started(1), 2)
            repeated = await submit(service, context, "key")
            assert not repeated.created
            adapter.release.set()
            assert (await asyncio.wait_for(service.wait(repeated.job.job_id), 2)).status == JobStatus.SUCCEEDED

    asyncio.run(scenario())

def test_close_waits_for_inflight_admission_and_adapter_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        repository.request_release.clear()
        await service.__aenter__()
        task = asyncio.create_task(submit(service, context, "key"))
        await asyncio.wait_for(repository.request_entered.wait(), 2)
        close = asyncio.create_task(service.aclose())
        await asyncio.sleep(0)
        repository.request_release.set()
        result = await task
        await asyncio.wait_for(close, 2)
        assert (await service.get(result.job.job_id)).status == JobStatus.CANCELLED
        assert adapter.active == 0
        with pytest.raises(RuntimeError):
            await submit(service, context, "new")

    asyncio.run(scenario())

def test_storage_failure_is_observable_and_does_not_leave_running_adapter(raw: dict, context) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        await service.__aenter__()
        repository.fail_writes = True
        adapter.release.set()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup):
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        with pytest.raises(ExceptionGroup):
            await service.aclose()
        assert adapter.active == 0
        assert (await service.get(result.job.job_id)).status == JobStatus.FAILED
        assert (await service.get_error(result.job.job_id)).code == "execution_error"

    asyncio.run(scenario())

def test_cancelled_close_still_waits_for_actual_cleanup(raw: dict, context) -> None:
    async def scenario() -> None:
        _, adapter, service = components(raw, context)
        adapter.cleanup_release = asyncio.Event()
        await service.__aenter__()
        result = await submit(service, context, "key")
        await asyncio.wait_for(adapter.wait_started(1), 2)
        close = asyncio.create_task(service.aclose())
        try:
            await asyncio.wait_for(adapter.cancel_started.wait(), 2)
            close.cancel()
            await asyncio.sleep(0)
            assert not close.done() and adapter.active == 1
            assert (await service.get(result.job.job_id)).status == JobStatus.CANCELLED
        finally:
            adapter.cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await close
        assert adapter.active == 0
        await service.join()

    asyncio.run(scenario())

@pytest.mark.parametrize("after_start", [False, True])
def test_start_failure_uses_saved_status_and_preserves_original_error(raw: dict, context, monkeypatch, after_start: bool) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)
        original_start = repository.start

        async def broken_start(identifier):
            if after_start:
                await original_start(identifier)
            raise RuntimeError("start failure")

        monkeypatch.setattr(repository, "start", broken_start)
        await service.__aenter__()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup) as failure:
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        assert len(failure.value.exceptions) == 1
        assert isinstance(failure.value.exceptions[0], RuntimeError)
        assert str(failure.value.exceptions[0]) == "start failure"
        job = await service.get(result.job.job_id)
        assert job.status == (JobStatus.FAILED if after_start else JobStatus.CANCELLED)
        assert (job.started_at is not None) == after_start
        assert job.finished_at is not None
        assert (await service.get_error(job.job_id)).code == "execution_error"
        assert await service.get_report(job.job_id) is None
        assert adapter.started == []
        with pytest.raises(ExceptionGroup):
            await service.aclose()

    asyncio.run(scenario())

def test_start_and_error_recording_failures_are_both_observable(raw: dict, context, monkeypatch) -> None:
    async def scenario() -> None:
        repository, adapter, service = components(raw, context)

        async def broken_start(identifier):
            raise RuntimeError("start failure")

        async def broken_record(identifier, error):
            raise ConnectionError("storage unavailable")

        monkeypatch.setattr(repository, "start", broken_start)
        monkeypatch.setattr(repository, "record_execution_error", broken_record)
        await service.__aenter__()
        result = await submit(service, context, "key")
        with pytest.raises(ExceptionGroup) as failure:
            await asyncio.wait_for(service.wait(result.job.job_id), 2)
        assert failure.value.subgroup(RuntimeError) is not None
        assert failure.value.subgroup(ConnectionError) is not None
        assert (await service.get(result.job.job_id)).status == JobStatus.PENDING
        assert adapter.active == 0 and adapter.started == []
        with pytest.raises(ExceptionGroup):
            await service.aclose()

    asyncio.run(scenario())