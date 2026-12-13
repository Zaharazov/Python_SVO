from dataclasses import dataclass
from typing import Protocol

from ..models import AnalysisContext
from ..registry import AnalyzerRegistry
from .models import AnalysisJob

@dataclass(frozen=True, slots=True)
class JobRequestResult:
    job: AnalysisJob
    created: bool

class JobRequestRepository(Protocol):
    async def request(
        self, submission_id: str, analyzer_id: str, context: AnalysisContext, *,
        requested_by: str, idempotency_key: str, allow_create: bool = True,
    ) -> JobRequestResult: ...

class JobRequestService:
    def __init__(self, repository: JobRequestRepository, registry: AnalyzerRegistry) -> None:
        self.repository = repository
        self.registry = registry

    async def submit(
        self, submission_id: str, analyzer_name: str, context: AnalysisContext, *,
        requested_by: str, idempotency_key: str, allow_create: bool = True,
    ) -> JobRequestResult:
        if not requested_by.strip() or not idempotency_key.strip():
            raise ValueError("Пользователь и ключ идемпотентности обязательны")
        analyzer = self.registry.create(analyzer_name)
        return await self.repository.request(
            submission_id, analyzer.analyzer_id, context,
            requested_by=requested_by, idempotency_key=idempotency_key, allow_create=allow_create,
        )