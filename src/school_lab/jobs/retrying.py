import asyncio
from collections.abc import Awaitable, Callable
from random import random

from ..models import AnalysisContext, AnalysisReport
from .adapters import ClosableJobAdapter, JobAdapter
from .retry import RetryPolicy, retry_operation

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
        return await retry_operation(
            lambda: self.adapter.run(submission_id, analyzer_name, context), self.policy,
            sleep=self.sleep, random_value=self.random_value,
        )

    async def aclose(self) -> None:
        if isinstance(self.adapter, ClosableJobAdapter):
            await self.adapter.aclose()