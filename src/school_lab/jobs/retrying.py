import asyncio
from collections.abc import Awaitable, Callable
from random import random

from ..models import AnalysisContext, AnalysisReport
from .adapters import ClosableJobAdapter, JobAdapter
from .failures import FailureKind, classify_failure
from .retry import RetryPolicy

class RetryingJobAdapter:
    def __init__(
        self, adapter: JobAdapter, policy: RetryPolicy, *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_value: Callable[[], float] = random,
    ) -> None:
        self.adapter = adapter
        self.policy = policy
        self.sleep = sleep
        self.random_value = random_value

    async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        for attempt_no in range(1, self.policy.max_attempts + 1):
            try:
                return await self.adapter.run(submission_id, analyzer_name, context)
            except Exception as error:
                failure = classify_failure(error)
                if failure.kind != FailureKind.TRANSIENT or attempt_no == self.policy.max_attempts:
                    raise
            await self.sleep(self.policy.delay_after(attempt_no, random_value=self.random_value))
        raise RuntimeError("Исчерпаны попытки анализа")

    async def aclose(self) -> None:
        if isinstance(self.adapter, ClosableJobAdapter):
            await self.adapter.aclose()