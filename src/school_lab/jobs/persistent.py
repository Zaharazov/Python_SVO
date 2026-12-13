import asyncio
import math
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from random import random
from types import TracebackType
from typing import Protocol, Self

from ..errors import AnalysisFailure
from ..models import AnalysisContext, AnalysisReport
from ..registry import AnalyzerRegistry
from .adapters import ClosableJobAdapter, JobAdapter, _wait_for_completion
from .models import AnalysisJob, JobStatus
from .failures import FailureKind, classify_failure
from .repository import JobError
from .requests import JobRequestRepository, JobRequestResult, JobRequestService
from .retry import RetryPolicy, retry_operation

class PersistentJobRepository(JobRequestRepository, Protocol):
    async def get(self, job_id: str) -> AnalysisJob | None: ...
    async def start(self, job_id: str) -> AnalysisJob: ...
    async def stop(self, job_id: str, status: JobStatus, error: JobError | None = None) -> AnalysisJob: ...
    async def record_execution_error(self, job_id: str, error: JobError) -> AnalysisJob: ...
    async def complete_if_running(self, job_id: str, report: AnalysisReport) -> AnalysisJob: ...
    async def get_context(self, job_id: str) -> AnalysisContext: ...
    async def recover_interrupted(self) -> None: ...
    async def get_report(self, job_id: str) -> AnalysisReport | None: ...
    async def get_error(self, job_id: str) -> JobError | None: ...
    async def begin_attempt(self, job_id: str, attempt_no: int) -> bool: ...
    async def fail_attempt(self, job_id: str, attempt_no: int, error: JobError) -> None: ...

class _AdapterFailure(Exception):
    def __init__(self, error: JobError) -> None:
        super().__init__(error.message)
        self.error = error

@dataclass(eq=False, slots=True)
class _Run:
    job: AnalysisJob
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    completed: asyncio.Event = field(default_factory=asyncio.Event)

class PersistentJobService:
    def __init__(
        self, repository: PersistentJobRepository, adapter: JobAdapter, registry: AnalyzerRegistry, *,
        concurrency_limit: int, queue_limit: int, job_timeout: float,
        retry_policy: RetryPolicy | None = None,
        retry_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        retry_random: Callable[[], float] = random,
    ) -> None:
        if type(concurrency_limit) is not int or concurrency_limit < 1:
            raise ValueError("concurrency_limit должен быть положительным")
        if type(queue_limit) is not int or queue_limit < 0:
            raise ValueError("queue_limit должен быть неотрицательным")
        if type(job_timeout) not in (int, float) or not math.isfinite(job_timeout) or job_timeout <= 0:
            raise ValueError("job_timeout должен быть конечным положительным числом")
        self.repository = repository
        self.adapter = adapter
        self.retry_policy = RetryPolicy() if retry_policy is None else retry_policy
        self.retry_sleep = retry_sleep
        self.retry_random = retry_random
        self.requests = JobRequestService(repository, registry)
        self.concurrency_limit, self.queue_limit, self.job_timeout = concurrency_limit, queue_limit, job_timeout
        self._waiting: deque[_Run] = deque()
        self._active: dict[str, asyncio.Task[None]] = {}
        self._runs: dict[str, _Run] = {}
        self._errors: list[Exception] = []
        self._lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self._started = False
        self._closed = False
        self._shutdown: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        async with self._lock:
            if self._closed or self._started:
                raise RuntimeError("Исполнитель уже запущен или закрыт")
            await self.repository.recover_interrupted()
            self._started = True
        return self

    async def submit(
        self, submission_id: str, analyzer_name: str, context: AnalysisContext, *,
        requested_by: str, idempotency_key: str,
    ) -> JobRequestResult:
        task = asyncio.create_task(self._submit(
            submission_id, analyzer_name, context, requested_by=requested_by, idempotency_key=idempotency_key,
        ))
        return await _wait_for_completion(task)

    async def _submit(
        self, submission_id: str, analyzer_name: str, context: AnalysisContext, *,
        requested_by: str, idempotency_key: str,
    ) -> JobRequestResult:
        async with self._lock:
            if not self._started or self._closed:
                raise RuntimeError("Исполнитель не запущен или закрыт")
            capacity = len(self._active) < self.concurrency_limit or len(self._waiting) < self.queue_limit
            result = await self.requests.submit(
                submission_id, analyzer_name, context, requested_by=requested_by,
                idempotency_key=idempotency_key, allow_create=capacity,
            )
            if result.created:
                run = _Run(result.job)
                self._runs[result.job.job_id] = run
                self._idle.clear()
                if len(self._active) < self.concurrency_limit:
                    self._launch(run)
                else:
                    self._waiting.append(run)
            return result

    def _launch(self, run: _Run) -> None:
        identifier = run.job.job_id
        task = asyncio.create_task(self._execute(run))
        self._active[identifier] = task
        task.add_done_callback(lambda completed: self._done(run, completed))

    async def _analyze(self, run: _Run, context: AnalysisContext) -> AnalysisReport:
        job = run.job
        for attempt_no in range(1, self.retry_policy.max_attempts + 1):
            if run.stop.is_set() or not await self.repository.begin_attempt(job.job_id, attempt_no):
                raise asyncio.CancelledError
            if run.stop.is_set():
                raise asyncio.CancelledError
            try:
                return await self.adapter.run(job.submission_id, job.analyzer_id, context)
            except Exception as exc:
                failure = classify_failure(exc)
                error = JobError(failure.code, "Временный отказ анализатора" if
                                 failure.kind == FailureKind.TRANSIENT else "Ошибка анализатора")
                await self.repository.fail_attempt(job.job_id, attempt_no, error)
                if failure.kind != FailureKind.TRANSIENT or attempt_no == self.retry_policy.max_attempts:
                    code = "adapter_error" if failure.code in {"analysis_error", "unexpected_error"} else failure.code
                    raise _AdapterFailure(JobError(code, error.message)) from exc
            await self.retry_sleep(self.retry_policy.delay_after(attempt_no, random_value=self.retry_random))
        raise RuntimeError("Исчерпаны попытки анализа")

    async def _execute(self, run: _Run) -> None:
        identifier = run.job.job_id
        work: asyncio.Task[AnalysisReport] | None = None
        saving: asyncio.Task[AnalysisJob] | None = None
        stopped: asyncio.Task[bool] | None = None
        try:
            job = await self.repository.start(identifier)
            if job.status != JobStatus.RUNNING or run.stop.is_set():
                return
            context = await self.repository.get_context(identifier)
            if run.stop.is_set():
                return
            deadline = asyncio.get_running_loop().time() + self.job_timeout
            work = asyncio.create_task(self._analyze(run, context))
            stopped = asyncio.create_task(run.stop.wait())
            done, _ = await asyncio.wait({work, stopped}, timeout=self.job_timeout, return_when=asyncio.FIRST_COMPLETED)
            if work not in done:
                if stopped not in done:
                    await self.repository.stop(identifier, JobStatus.TIMED_OUT, JobError("timeout", "Время анализа истекло"))
                return
            if work.cancelled():
                raise asyncio.CancelledError
            try:
                report = work.result()
            except _AdapterFailure as exc:
                await self.repository.stop(identifier, JobStatus.FAILED, exc.error)
                return
            saving = asyncio.create_task(retry_operation(
                lambda: self.repository.complete_if_running(identifier, report), self.retry_policy,
                sleep=self.retry_sleep, random_value=self.retry_random,
            ))
            remaining = max(0, deadline - asyncio.get_running_loop().time())
            done, _ = await asyncio.wait({saving, stopped}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if saving in done:
                try:
                    saving.result()
                except (AnalysisFailure, ValueError):
                    await self.repository.stop(identifier, JobStatus.FAILED, JobError(
                        "invalid_report", "Отчёт анализатора не прошёл проверку",
                    ))
            elif stopped not in done:
                await self.repository.stop(identifier, JobStatus.TIMED_OUT, JobError("timeout", "Время анализа истекло"))
        except asyncio.CancelledError:
            await _wait_for_completion(asyncio.create_task(self.repository.stop(identifier, JobStatus.CANCELLED)))
            raise
        except Exception as exc:
            try:
                await self.repository.record_execution_error(identifier, JobError(
                    "execution_error", "Не удалось выполнить или сохранить анализ",
                ))
            except Exception as failure:
                raise ExceptionGroup("Ошибка выполнения и сохранения статуса", [exc, failure]) from exc
            raise
        finally:
            children = [task for task in (work, saving, stopped) if task is not None]
            for task in children:
                if not task.done():
                    task.cancel()
            await _wait_for_completion(asyncio.gather(*children, return_exceptions=True))

    def _done(self, run: _Run, task: asyncio.Task[None]) -> None:
        self._active.pop(run.job.job_id)
        if not task.cancelled():
            error = task.exception()
            if isinstance(error, Exception):
                self._errors.append(error)
        run.completed.set()
        while not self._closed and self._waiting and len(self._active) < self.concurrency_limit:
            self._launch(self._waiting.popleft())
        if not self._active and not self._waiting:
            self._idle.set()

    async def get(self, job_id: str) -> AnalysisJob:
        job = await self.repository.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    async def get_report(self, job_id: str) -> AnalysisReport | None:
        await self.get(job_id)
        return await self.repository.get_report(job_id)

    async def get_error(self, job_id: str) -> JobError | None:
        await self.get(job_id)
        return await self.repository.get_error(job_id)

    async def cancel(self, job_id: str) -> AnalysisJob:
        async def locked() -> AnalysisJob:
            async with self._lock:
                return await self._cancel(job_id)
        return await _wait_for_completion(asyncio.create_task(locked()))

    async def _cancel(self, job_id: str) -> AnalysisJob:
        job = await self.repository.stop(job_id, JobStatus.CANCELLED)
        run = self._runs.get(job_id)
        if run is not None and job.status == JobStatus.CANCELLED:
            run.stop.set()
            if run in self._waiting:
                self._waiting.remove(run)
                run.completed.set()
                if not self._waiting and not self._active:
                    self._idle.set()
        return job

    async def wait(self, job_id: str) -> AnalysisJob:
        run = self._runs.get(job_id)
        if run is not None:
            await run.completed.wait()
        self._raise_errors()
        return await self.get(job_id)

    def _raise_errors(self) -> None:
        if self._errors:
            raise ExceptionGroup("Ошибки сохранения или выполнения заданий", self._errors)

    async def join(self) -> None:
        await self._idle.wait()
        self._raise_errors()

    async def _stop(self) -> None:
        try:
            async with self._lock:
                for run in list(self._waiting) + [self._runs[key] for key in list(self._active)]:
                    await self._cancel(run.job.job_id)
        finally:
            for identifier in list(self._active):
                self._runs[identifier].stop.set()
            await asyncio.gather(*list(self._active.values()), return_exceptions=True)
            if isinstance(self.adapter, ClosableJobAdapter):
                await self.adapter.aclose()
        self._raise_errors()

    async def aclose(self) -> None:
        self._closed = True
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(self._stop())
        await _wait_for_completion(self._shutdown)

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        await self.aclose()