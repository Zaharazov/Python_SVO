import asyncio
import threading

import pytest

from job_helpers import ControlledJobAdapter
from school_lab.analysis_service import AnalysisService
from school_lab.app import build_application
from school_lab.errors import AnalysisFailure
from school_lab.jobs.adapters import JobAdapter, ThreadedAnalysisAdapter
from school_lab.models import AnalysisContext, AnalysisReport

class BlockingAnalysisService(AnalysisService):
    def __init__(self, report: AnalysisReport, *, fail: bool = False) -> None:
        self.report = report
        self.fail = fail
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.finished = asyncio.Event()
        self.threads: list[threading.Thread] = []

    def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        self.threads.append(threading.current_thread())
        self.loop.call_soon_threadsafe(self.started.set)
        try:
            if not self.release.wait(timeout=5):
                raise TimeoutError("Тест не освободил поток")
            if self.fail:
                raise AnalysisFailure("Ошибка в потоке")
            return self.report
        finally:
            self.loop.call_soon_threadsafe(self.finished.set)

@pytest.fixture
def report(raw: dict[str, object], context: AnalysisContext) -> AnalysisReport:
    app = build_application()
    app.adapter.accept_payload(raw)
    return app.analysis_service.run("sub-100", "length", context)

def test_threaded_adapter_runs_existing_analysis_service(raw: dict[str, object], context: AnalysisContext) -> None:
    async def scenario() -> None:
        app = build_application()
        app.adapter.accept_payload(raw)
        async with ThreadedAnalysisAdapter(app.analysis_service, max_workers=1) as adapter:
            contract: JobAdapter = adapter
            result = await contract.run("sub-100", "length", context)
            assert result.submission_id == "sub-100" and result.analyzer_id == "length"
            assert result.findings
            with pytest.raises(AnalysisFailure):
                await adapter.run("missing", "length", context)
            assert (await adapter.run("sub-100", "length", context)).analyzer_id == "length"

    asyncio.run(scenario())

def test_sync_work_leaves_event_loop_responsive_and_closes_threads(report: AnalysisReport, context: AnalysisContext) -> None:
    async def scenario() -> None:
        service = BlockingAnalysisService(report)
        async with ThreadedAnalysisAdapter(service, max_workers=1) as adapter:
            task = asyncio.create_task(adapter.run("sub-100", "length", context))
            try:
                await asyncio.wait_for(service.started.wait(), timeout=2)
                assert service.threads[0] is not threading.current_thread()
                assert not task.done()
            finally:
                service.release.set()
            assert await task is report
        assert service.finished.is_set()
        assert not any(t.is_alive() for t in service.threads)

    asyncio.run(scenario())

@pytest.mark.parametrize("fail", [False, True])
def test_cancellation_waits_for_real_completion_even_after_second_cancel(
    report: AnalysisReport, context: AnalysisContext, fail: bool,
) -> None:
    async def scenario() -> None:
        service = BlockingAnalysisService(report, fail=fail)
        async with ThreadedAnalysisAdapter(service, max_workers=1) as adapter:
            task = asyncio.create_task(adapter.run("sub-100", "length", context))
            try:
                await asyncio.wait_for(service.started.wait(), timeout=2)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
                assert not service.finished.is_set()
            finally:
                service.release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert service.finished.is_set()
        assert not any(t.is_alive() for t in service.threads)

    asyncio.run(scenario())

def test_close_waits_for_work_and_survives_cancellation(report: AnalysisReport, context: AnalysisContext) -> None:
    async def scenario() -> None:
        service = BlockingAnalysisService(report)
        adapter = ThreadedAnalysisAdapter(service, max_workers=1)
        task = asyncio.create_task(adapter.run("sub-100", "length", context))
        close = None
        try:
            await asyncio.wait_for(service.started.wait(), timeout=2)
            close = asyncio.create_task(adapter.aclose())
            await asyncio.sleep(0)
            close.cancel()
            await asyncio.sleep(0)
            assert not close.done()
            with pytest.raises(RuntimeError):
                await adapter.run("sub-100", "length", context)
        finally:
            service.release.set()
            await task
            if close is not None:
                with pytest.raises(asyncio.CancelledError):
                    await close
            await adapter.aclose()
        assert not any(t.is_alive() for t in service.threads)
        with pytest.raises(RuntimeError):
            async with adapter:
                pass

    asyncio.run(scenario())

@pytest.mark.parametrize("workers", [0, -1, True])
def test_invalid_worker_limit_is_rejected(workers: int) -> None:
    with pytest.raises(ValueError):
        ThreadedAnalysisAdapter(build_application().analysis_service, max_workers=workers)

def test_controlled_adapter_tracks_concurrency(report: AnalysisReport, context: AnalysisContext) -> None:
    async def scenario() -> None:
        adapter = ControlledJobAdapter(report)
        tasks = [asyncio.create_task(adapter.run(str(i), "length", context)) for i in range(3)]
        try:
            await asyncio.wait_for(adapter.wait_started(3), timeout=2)
            assert adapter.active == adapter.peak_active == 3
            assert not any(t.done() for t in tasks)
        finally:
            adapter.release.set()
            results = await asyncio.gather(*tasks)
        assert results == [report] * 3
        assert adapter.active == 0 and adapter.finished == 3

    asyncio.run(scenario())

@pytest.mark.parametrize("mode", ["error", "hang"])
def test_controlled_adapter_error_and_hang_are_managed(
    report: AnalysisReport, context: AnalysisContext, mode: str,
) -> None:
    async def scenario() -> None:
        adapter = ControlledJobAdapter(report, mode=mode)
        task = asyncio.create_task(adapter.run("sub-100", "length", context))
        try:
            await asyncio.wait_for(adapter.wait_started(1), timeout=2)
            if mode == "error":
                adapter.release.set()
                with pytest.raises(AnalysisFailure):
                    await task
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert adapter.active == 0 and adapter.finished == 1

    asyncio.run(scenario())