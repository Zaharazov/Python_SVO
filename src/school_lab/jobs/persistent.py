import asyncio
import math
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from random import random
from time import perf_counter
from types import TracebackType
from typing import Protocol, Self

from ..errors import AnalysisFailure
from ..models import AnalysisContext, AnalysisReport
from ..registry import AnalyzerRegistry
from .adapters import ClosableJobAdapter, JobAdapter, _wait_for_completion
from .models import AnalysisAttempt, AnalysisJob, JobStatus
from .failures import FailureKind, classify_failure, safe_execution_errors
from .repository import JobError
from .requests import JobRequestRepository, JobRequestResult, JobRequestService
from .retry import RetryPolicy, retry_operation
from .telemetry import JobEvent, JobJournal, JobSummary, current_correlation_id

class PersistentJobRepository(JobRequestRepository, Protocol):
    async def get(self, job_id: str) -> AnalysisJob | None: ...
    async def start(self, job_id: str) -> AnalysisJob: ...
    async def stop(self, job_id: str, status: JobStatus, error: JobError | None = None) -> AnalysisJob: ...
    async def record_execution_error(self, job_id: str, error: JobError) -> AnalysisJob: ...
    async def complete_if_running(self, job_id: str, report: AnalysisReport) -> AnalysisJob: ...
    async def get_context(self, job_id: str) -> AnalysisContext: ...
    async def recover_interrupted(self) -> list[AnalysisJob]: ...
    async def get_report(self, job_id: str) -> AnalysisReport | None: ...
    async def get_error(self, job_id: str) -> JobError | None: ...
    async def begin_attempt(self, job_id: str, attempt_no: int) -> bool: ...
    async def fail_attempt(self, job_id: str, attempt_no: int, error: JobError) -> None: ...
    async def attempts(self, job_id: str) -> list[AnalysisAttempt]: ...

class _AdapterFailure(Exception):
    def __init__(self, error: JobError) -> None:
        super().__init__(error.message)
        self.error = error

@dataclass(eq=False, slots=True)
class _Run:
    job: AnalysisJob
    correlation_id: str
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    completed: asyncio.Event = field(default_factory=asyncio.Event)
    attempt_no: int = 0
    analyzer_version: str | None = None
    error_code: str | None = None
    started: float | None = None
    duration_ms: float = 0
    analysis_retries: int = 0
    save_retries: int = 0
    finished_logged: bool = False

class PersistentJobService:
    def __init__(
        self, repository: PersistentJobRepository, adapter: JobAdapter, registry: AnalyzerRegistry, *,
        concurrency_limit: int, queue_limit: int, job_timeout: float,
        retry_policy: RetryPolicy | None = None,
        retry_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        retry_random: Callable[[], float] = random,
        journal: JobJournal | None = None,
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
        self.journal = JobJournal() if journal is None else journal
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
            for job in await self.repository.recover_interrupted():
                history = await self.repository.attempts(job.job_id)
                self.journal.write(JobEvent(
                    "job_recovered", current_correlation_id(), job.job_id,
                    history[-1].attempt_no if history else 0, job.status, None, "interrupted", None,
                ))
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
                run = _Run(result.job, current_correlation_id())
                self._runs[result.job.job_id] = run
                self._event(run, "job_queued")
                self._idle.clear()
                if len(self._active) < self.concurrency_limit:
                    self._launch(run)
                else:
                    self._waiting.append(run)
            else:
                existing = self._runs.get(result.job.job_id)
                self.journal.write(JobEvent(
                    "request_repeated", current_correlation_id(), result.job.job_id,
                    existing.attempt_no if existing else 0, result.job.status, 0, None,
                    existing.analyzer_version if existing else None,
                ))
            return result

    def _event(self, run: _Run, event: str) -> None:
        duration = run.duration_ms if run.finished_logged else (
            0 if run.started is None else max(0, (perf_counter() - run.started) * 1000)
        )
        self.journal.write(JobEvent(
            event, run.correlation_id, run.job.job_id, run.attempt_no,
            run.job.status, round(duration, 3), run.error_code, run.analyzer_version,
        ))

    def _finished(self, run: _Run) -> None:
        if not run.finished_logged:
            run.duration_ms = 0 if run.started is None else max(0, (perf_counter() - run.started) * 1000)
            run.finished_logged = True
            self._event(run, "job_finished")

    def summary(self) -> JobSummary:
        counts = {status.value: 0 for status in JobStatus}
        for run in self._runs.values():
            counts[run.job.status.value] += 1
        analysis = sum(run.analysis_retries for run in self._runs.values())
        saving = sum(run.save_retries for run in self._runs.values())
        return JobSummary(counts, round(sum(run.duration_ms for run in self._runs.values()), 3),
                          analysis + saving, analysis, saving)

    @property
    def ready(self) -> bool:
        return self._started and not self._closed and not self._errors

    async def _stop_run(self, run: _Run, status: JobStatus, error: JobError) -> None:
        run.job = await self.repository.stop(run.job.job_id, status, error)
        run.error_code = None if run.job.status == JobStatus.SUCCEEDED else error.code
        self._event(run, "job_status")

    def _save_retry(self, run: _Run, attempt_no: int, error_code: str) -> None:
        run.save_retries += 1
        run.error_code = error_code
        self._event(run, "result_retry")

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
            run.attempt_no = attempt_no
            run.analysis_retries += int(attempt_no > 1)
            run.error_code = None
            if run.stop.is_set():
                raise asyncio.CancelledError
            self._event(run, "attempt_started")
            try:
                return await self.adapter.run(job.submission_id, job.analyzer_id, context)
            except Exception as exc:
                failure = classify_failure(exc)
                error = JobError(failure.code, "Временный отказ анализатора" if
                                 failure.kind == FailureKind.TRANSIENT else "Ошибка анализатора")
                await self.repository.fail_attempt(job.job_id, attempt_no, error)
                run.error_code = failure.code
                self._event(run, "attempt_failed")
                if failure.kind != FailureKind.TRANSIENT or attempt_no == self.retry_policy.max_attempts:
                    code = "adapter_error" if failure.code in {"analysis_error", "unexpected_error"} else failure.code
                    raise _AdapterFailure(JobError(code, error.message)) from exc
            self._event(run, "retry_scheduled")
            await self.retry_sleep(self.retry_policy.delay_after(attempt_no, random_value=self.retry_random))
        raise RuntimeError("Исчерпаны попытки анализа")

    async def _execute(self, run: _Run) -> None:
        identifier = run.job.job_id
        work: asyncio.Task[AnalysisReport] | None = None
        saving: asyncio.Task[AnalysisJob] | None = None
        stopped: asyncio.Task[bool] | None = None
        run.started = perf_counter()
        try:
            job = await self.repository.start(identifier)
            if run.job.status in (JobStatus.PENDING, JobStatus.RUNNING):
                run.job = job
            if job.status != JobStatus.RUNNING or run.stop.is_set():
                return
            context = await self.repository.get_context(identifier)
            if run.stop.is_set():
                return
            run.analyzer_version = self.requests.registry.create(job.analyzer_id).analyzer_version
            self._event(run, "job_started")
            deadline = asyncio.get_running_loop().time() + self.job_timeout
            work = asyncio.create_task(self._analyze(run, context))
            stopped = asyncio.create_task(run.stop.wait())
            done, _ = await asyncio.wait({work, stopped}, timeout=self.job_timeout, return_when=asyncio.FIRST_COMPLETED)
            if work not in done:
                if stopped not in done:
                    await self._stop_run(run, JobStatus.TIMED_OUT, JobError("timeout", "Время анализа истекло"))
                return
            if work.cancelled():
                raise asyncio.CancelledError
            try:
                report = work.result()
            except _AdapterFailure as exc:
                await self._stop_run(run, JobStatus.FAILED, exc.error)
                return
            saving = asyncio.create_task(retry_operation(
                lambda: self.repository.complete_if_running(identifier, report), self.retry_policy,
                sleep=self.retry_sleep, random_value=self.retry_random,
                on_retry=lambda attempt, code: self._save_retry(run, attempt, code),
            ))
            remaining = max(0, deadline - asyncio.get_running_loop().time())
            done, _ = await asyncio.wait({saving, stopped}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if saving in done:
                try:
                    run.job = saving.result()
                    if run.job.status == JobStatus.SUCCEEDED:
                        run.error_code = None
                        run.analyzer_version = report.analyzer_version
                except (AnalysisFailure, ValueError):
                    await self._stop_run(run, JobStatus.FAILED, JobError(
                        "invalid_report", "Отчёт анализатора не прошёл проверку",
                    ))
            elif stopped not in done:
                await self._stop_run(run, JobStatus.TIMED_OUT, JobError("timeout", "Время анализа истекло"))
        except asyncio.CancelledError:
            run.job = await _wait_for_completion(asyncio.create_task(self.repository.stop(identifier, JobStatus.CANCELLED)))
            raise
        except Exception as exc:
            run.error_code = "execution_error"
            self._event(run, "execution_error")
            try:
                run.job = await self.repository.record_execution_error(identifier, JobError(
                    "execution_error", "Не удалось выполнить или сохранить анализ",
                ))
                if run.job.status == JobStatus.SUCCEEDED:
                    run.error_code = None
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
                self._errors.extend(safe_execution_errors(error, run.job.job_id))
        if run.job.status in (JobStatus.SUCCEEDED, JobStatus.CANCELLED):
            run.error_code = None
        self._finished(run)
        run.completed.set()
        while not self._closed and self._waiting and len(self._active) < self.concurrency_limit:
            self._launch(self._waiting.popleft())
        if not self._active and not self._waiting:
            self._idle.set()
            if not self._closed:
                self.journal.summary(self.summary())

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
        if run is not None:
            run.job = job
        if run is not None and job.status == JobStatus.CANCELLED:
            run.stop.set()
            run.error_code = None
            self._event(run, "job_cancelled")
            if run in self._waiting:
                self._waiting.remove(run)
                self._finished(run)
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
            raise ExceptionGroup("Ошибки сохранения или выполнения заданий", self._errors) from None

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
        self.journal.summary(self.summary())
        self._raise_errors()

    async def aclose(self) -> None:
        self._closed = True
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(self._stop())
        try:
            await _wait_for_completion(self._shutdown)
        except Exception as error:
            raise ExceptionGroup("Ошибка остановки исполнителя", safe_execution_errors(error, "shutdown")) from None

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        await self.aclose()