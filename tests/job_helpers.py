import asyncio
from typing import Literal

from school_lab.errors import AnalysisFailure
from school_lab.models import AnalysisContext, AnalysisReport

class ControlledJobAdapter:
    def __init__(
        self, report: AnalysisReport, *, mode: Literal["success", "error", "hang"] = "success",
        reports: dict[str, AnalysisReport] | None = None,
        errors: set[str] | None = None, hangs: set[str] | None = None,
    ) -> None:
        self.report = report
        self.mode = mode
        self.reports = {} if reports is None else reports
        self.errors = set() if errors is None else errors
        self.hangs = set() if hangs is None else hangs
        self.release = asyncio.Event()
        self._condition = asyncio.Condition()
        self._never = asyncio.Event()
        self.started: list[str] = []
        self.active = 0
        self.peak_active = 0
        self.finished = 0
        self.cancel_started = asyncio.Event()
        self.cleanup_release: asyncio.Event | None = None

    async def wait_started(self, count: int) -> None:
        async with self._condition:
            await self._condition.wait_for(lambda: len(self.started) >= count)

    async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            async with self._condition:
                self.started.append(submission_id)
                self._condition.notify_all()
            await (self._never if self.mode == "hang" or submission_id in self.hangs else self.release).wait()
            if self.mode == "error" or submission_id in self.errors:
                raise AnalysisFailure("Управляемая ошибка адаптера")
            return self.reports.get(submission_id, self.report)
        except asyncio.CancelledError:
            self.cancel_started.set()
            if self.cleanup_release is not None:
                await self.cleanup_release.wait()
            raise
        finally:
            self.active -= 1
            self.finished += 1