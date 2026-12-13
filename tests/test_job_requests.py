import asyncio

import pytest

from school_lab.analyzers import LengthAnalyzer
from school_lab.errors import AnalysisFailure
from school_lab.hashing import stable_hash
from school_lab.jobs.models import AnalysisJob
from school_lab.jobs.requests import JobRequestResult, JobRequestService
from school_lab.registry import AnalyzerRegistry

class RecordingRepository:
    def __init__(self, result: JobRequestResult) -> None:
        self.result = result
        self.calls = []

    async def request(self, submission_id, analyzer_id, context, *, requested_by, idempotency_key, allow_create=True):
        self.calls.append((submission_id, analyzer_id, context, requested_by, idempotency_key))
        return self.result

@pytest.mark.parametrize("created", [True, False])
def test_request_service_preserves_repository_result_and_request_metadata(context, created: bool) -> None:
    async def scenario() -> None:
        job = AnalysisJob("job", "sub-100", "hash", "length", stable_hash(context.config_payload()))
        result = JobRequestResult(job, created)
        repository = RecordingRepository(result)
        registry = AnalyzerRegistry()
        registry.register("length", LengthAnalyzer)
        service = JobRequestService(repository, registry)
        assert await service.submit("sub-100", "length", context, requested_by="student", idempotency_key="key") is result
        assert repository.calls == [("sub-100", "length", context, "student", "key")]

    asyncio.run(scenario())

@pytest.mark.parametrize("actor,key", [("", "key"), (" ", "key"), ("student", ""), ("student", " ")])
def test_empty_request_metadata_is_rejected_before_repository(context, actor: str, key: str) -> None:
    async def scenario() -> None:
        job = AnalysisJob("job", "sub-100", "hash", "length", "config")
        repository = RecordingRepository(JobRequestResult(job, True))
        service = JobRequestService(repository, AnalyzerRegistry())
        with pytest.raises(ValueError):
            await service.submit("sub-100", "length", context, requested_by=actor, idempotency_key=key)
        assert repository.calls == []

    asyncio.run(scenario())

def test_unknown_analyzer_does_not_create_job(context) -> None:
    async def scenario() -> None:
        job = AnalysisJob("job", "sub-100", "hash", "length", "config")
        repository = RecordingRepository(JobRequestResult(job, True))
        service = JobRequestService(repository, AnalyzerRegistry())
        with pytest.raises(AnalysisFailure):
            await service.submit("sub-100", "missing", context, requested_by="student", idempotency_key="key")
        assert repository.calls == []

    asyncio.run(scenario())