import asyncio
from typing import Literal

from school_lab.errors import AnalysisFailure
from school_lab.models import AnalysisContext, AnalysisReport

class ControlledJobAdapter:
    def __init__(self, report: AnalysisReport, *, mode: Literal["success", "error", "hang"] = "success") -> None:
        self.report = report
        self.mode = mode
        self.release = asyncio.Event()
        self._condition = asyncio.Condition()
        self._never = asyncio.Event()
        self.started: list[str] = []
        self.active = 0
        self.peak_active = 0
        self.finished = 0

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
            await (self._never if self.mode == "hang" else self.release).wait()
            if self.mode == "error":
                raise AnalysisFailure("Управляемая ошибка адаптера")
            return self.report
        finally:
            self.active -= 1
            self.finished += 1