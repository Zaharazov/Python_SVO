import asyncio
import math
from collections import deque
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from ..analyzers import validate_report
from ..models import AnalysisContext, Submission
from .adapters import JobAdapter, _wait_for_completion
from .models import AnalysisJob, JobStatus
from .repository import JobError, JobRepository

class QueueFullError(RuntimeError):
    pass

@runtime_checkable
class _ClosableAdapter(Protocol):
    async def aclose(self) -> None: ...

@dataclass(frozen=True, slots=True)
class _Request:
    job: AnalysisJob
    submission: Submission
    context: AnalysisContext

class JobExecutor:
    def __init__(
        self, repository: JobRepository, adapter: JobAdapter, *,
        concurrency_limit: int, queue_limit: int, job_timeout: float,
    ) -> None:
        if type(concurrency_limit) is not int or concurrency_limit < 1:
            raise ValueError("concurrency_limit должен быть положительным")
        if type(queue_limit) is not int or queue_limit < 0:
            raise ValueError("queue_limit должен быть неотрицательным")
        if type(job_timeout) not in (int, float) or not math.isfinite(job_timeout) or job_timeout <= 0:
            raise ValueError("job_timeout должен быть конечным положительным числом")
        self.repository = repository
        self.adapter = adapter
        self.concurrency_limit = concurrency_limit
        self.queue_limit = queue_limit
        self.job_timeout = job_timeout
        self._waiting: deque[_Request] = deque()
        self._active: dict[str, asyncio.Task[None]] = {}
        self._completed: dict[str, asyncio.Event] = {}
        self._idle = asyncio.Event()
        self._idle.set()
        self._closed = False
        self._shutdown: asyncio.Task[None] | None = None

    def enqueue(self, job: AnalysisJob, submission: Submission, context: AnalysisContext) -> None:
        asyncio.get_running_loop()
        if self._closed:
            raise RuntimeError("Исполнитель закрыт")
        if len(self._active) >= self.concurrency_limit and len(self._waiting) >= self.queue_limit:
            raise QueueFullError("Очередь анализа заполнена")
        if job.status != JobStatus.PENDING:
            raise ValueError("Поставить можно только pending-задание")
        self.repository.add(job)
        self._completed[job.job_id] = asyncio.Event()
        self._idle.clear()
        request = _Request(job, submission, context)
        if len(self._active) < self.concurrency_limit:
            self._launch(request)
        else:
            self._waiting.append(request)

    def _launch(self, request: _Request) -> None:
        identifier = request.job.job_id
        task = asyncio.create_task(self._execute(request))
        self._active[identifier] = task
        task.add_done_callback(lambda completed: self._done(identifier, completed))

    async def _execute(self, request: _Request) -> None:
        identifier = request.job.job_id
        self.repository.transition(identifier, JobStatus.RUNNING)
        timeout = asyncio.get_running_loop().call_later(self.job_timeout, self._expire, identifier)
        try:
            report = await self.adapter.run(
                request.job.submission_id, request.job.analyzer_id, request.context,
            )
            job = self.repository.get(identifier)
            if job is None or job.status != JobStatus.RUNNING:
                return
            try:
                validate_report(report, request.submission, request.context)
                self.repository.complete(identifier, report)
            except Exception as exc:
                self.repository.fail(identifier, JobStatus.FAILED, JobError("invalid_report", str(exc) or type(exc).__name__))
        except asyncio.CancelledError:
            job = self.repository.get(identifier)
            if job is not None and job.status == JobStatus.RUNNING:
                self.repository.transition(identifier, JobStatus.CANCELLED)
            raise
        except Exception as exc:
            job = self.repository.get(identifier)
            if job is not None and job.status == JobStatus.RUNNING:
                self.repository.fail(identifier, JobStatus.FAILED, JobError("adapter_error", str(exc) or type(exc).__name__))
        finally:
            timeout.cancel()

    def _expire(self, identifier: str) -> None:
        job = self.repository.get(identifier)
        if job is not None and job.status == JobStatus.RUNNING:
            self.repository.fail(identifier, JobStatus.TIMED_OUT, JobError("timeout", "Время анализа истекло"))
            self._active[identifier].cancel()

    def _done(self, identifier: str, task: asyncio.Task[None]) -> None:
        self._active.pop(identifier)
        if task.cancelled():
            job = self.repository.get(identifier)
            if job is not None and job.status == JobStatus.PENDING:
                self.repository.transition(identifier, JobStatus.CANCELLED)
        else:
            task.exception()
        self._completed[identifier].set()
        while not self._closed and self._waiting and len(self._active) < self.concurrency_limit:
            self._launch(self._waiting.popleft())
        if not self._active and not self._waiting:
            self._idle.set()

    def cancel(self, job_id: str) -> AnalysisJob:
        job = self.repository.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
            return job
        for request in self._waiting:
            if request.job.job_id == job_id:
                self._waiting.remove(request)
                job = self.repository.transition(job_id, JobStatus.CANCELLED)
                self._completed[job_id].set()
                return job
        task = self._active.get(job_id)
        if task is not None:
            job = self.repository.transition(job_id, JobStatus.CANCELLED)
            task.cancel()
        return job

    async def wait(self, job_id: str) -> AnalysisJob:
        await self._completed[job_id].wait()
        job = self.repository.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    async def join(self) -> None:
        await self._idle.wait()

    async def _stop(self) -> None:
        tasks = list(self._active.values())
        await asyncio.gather(*tasks, return_exceptions=True)
        if isinstance(self.adapter, _ClosableAdapter):
            await self.adapter.aclose()
        self._idle.set()

    async def aclose(self) -> None:
        self._closed = True
        if self._shutdown is None:
            for request in list(self._waiting):
                self.cancel(request.job.job_id)
            for identifier in list(self._active):
                self.cancel(identifier)
            self._shutdown = asyncio.create_task(self._stop())
        await _wait_for_completion(self._shutdown)

    async def __aenter__(self) -> Self:
        if self._closed:
            raise RuntimeError("Исполнитель закрыт")
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        await self.aclose()