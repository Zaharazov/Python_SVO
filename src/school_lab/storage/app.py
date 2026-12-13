from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..analysis_service import AnalysisService
from ..app import build_application
from ..jobs.adapters import JobAdapter, ThreadedAnalysisAdapter
from ..jobs.persistent import PersistentJobService
from ..jobs.retry import RetryPolicy
from ..models import AnalysisContext, AnalysisReport
from ..registry import AnalyzerRegistry
from ..repositories import InMemorySubmissionRepository
from .repositories import PostgresJobRepository, PostgresSubmissionRepository

class _StoredAnalysisAdapter:
    def __init__(self, submissions: PostgresSubmissionRepository, registry: AnalyzerRegistry) -> None:
        self.submissions, self.registry = submissions, registry

    async def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        value = await self.submissions.get(submission_id)
        if value is None:
            raise KeyError(submission_id)
        snapshot = InMemorySubmissionRepository()
        snapshot.add(value)
        analysis = AnalysisService(snapshot, self.registry)
        async with ThreadedAnalysisAdapter(analysis, max_workers=1) as adapter:
            return await adapter.run(submission_id, analyzer_name, context)

@dataclass(frozen=True, slots=True)
class PersistentJobApplication:
    submissions: PostgresSubmissionRepository
    repository: PostgresJobRepository
    service: PersistentJobService

@asynccontextmanager
async def build_persistent_application(
    sessions: async_sessionmaker[AsyncSession], *, concurrency_limit: int = 3, queue_limit: int = 20,
    job_timeout: float = 5, registry: AnalyzerRegistry | None = None, adapter: JobAdapter | None = None,
    retry_policy: RetryPolicy | None = None,
) -> AsyncIterator[PersistentJobApplication]:
    registry = build_application().analysis_service.registry if registry is None else registry
    submissions, repository = PostgresSubmissionRepository(sessions), PostgresJobRepository(sessions)
    selected = _StoredAnalysisAdapter(submissions, registry) if adapter is None else adapter
    async with PersistentJobService(
        repository, selected, registry, concurrency_limit=concurrency_limit, queue_limit=queue_limit,
        job_timeout=job_timeout, retry_policy=retry_policy,
    ) as service:
        yield PersistentJobApplication(submissions, repository, service)