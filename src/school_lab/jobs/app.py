from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from ..app import DemoApplication, build_application
from .adapters import ThreadedAnalysisAdapter
from .executor import JobExecutor
from .repository import InMemoryJobRepository
from .service import JobService

@dataclass(frozen=True, slots=True)
class JobApplication:
    application: DemoApplication
    repository: InMemoryJobRepository
    executor: JobExecutor
    service: JobService

@asynccontextmanager
async def build_job_application(
    *, concurrency_limit: int = 3, queue_limit: int = 20, job_timeout: float = 5,
    application: DemoApplication | None = None,
) -> AsyncIterator[JobApplication]:
    base = build_application() if application is None else application
    repository = InMemoryJobRepository()
    async with ThreadedAnalysisAdapter(base.analysis_service, max_workers=concurrency_limit) as adapter:
        async with JobExecutor(
            repository, adapter, concurrency_limit=concurrency_limit,
            queue_limit=queue_limit, job_timeout=job_timeout,
        ) as executor:
            yield JobApplication(
                base, repository, executor, JobService(base.repository, base.analysis_service.registry, executor),
            )