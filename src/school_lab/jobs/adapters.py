import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import TracebackType
from typing import Protocol, Self, TypeVar, runtime_checkable

from ..analysis_service import AnalysisService
from ..models import AnalysisContext, AnalysisReport

class JobAdapter(Protocol):
    async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport: ...

@runtime_checkable
class ClosableJobAdapter(JobAdapter, Protocol):
    async def aclose(self) -> None: ...

T = TypeVar("T")

async def _wait_for_completion(future: asyncio.Future[T]) -> T:
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not future.cancelled():
            future.exception()
        raise

class ThreadedAnalysisAdapter:
    def __init__(self, service: AnalysisService, *, max_workers: int) -> None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers должен быть положительным целым числом")
        self._service = service
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._closed = False
        self._shutdown: asyncio.Task[None] | None = None

    async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        if self._closed:
            raise RuntimeError("Адаптер уже закрыт")
        future = asyncio.get_running_loop().run_in_executor(
            self._executor, self._service.run, submission_id, analyzer_name, context,
        )
        return await _wait_for_completion(future)

    async def aclose(self) -> None:
        self._closed = True
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(asyncio.to_thread(self._executor.shutdown, wait=True))
        await _wait_for_completion(self._shutdown)

    async def __aenter__(self) -> Self:
        if self._closed:
            raise RuntimeError("Адаптер уже закрыт")
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        await self.aclose()