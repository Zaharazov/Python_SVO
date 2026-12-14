from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Annotated, Protocol, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..errors import SubmissionError
from ..jobs.models import AnalysisJob
from ..jobs.repository import JobError
from ..jobs.requests import JobRequestResult
from ..models import AnalysisContext, AnalysisReport, Assignment, Submission, TeacherDecision, DecisionOutcome
from ..services import Acceptance
from .access import AccessService
from .auth import AuthenticationError, Principal, TokenAuthAdapter
from .schemas import AnalysisRequest, AnalysisResponse, DecisionRequest, JobResponse, SubmissionRequest, SubmissionResponse

class SubmissionStore(Protocol):
    async def get(self, submission_id: str) -> Submission | None: ...
    async def accept(self, value: Submission) -> Acceptance: ...

class JobStore(Protocol):
    async def get(self, job_id: str) -> AnalysisJob | None: ...
    async def reports_for_submission(self, submission_id: str) -> list[AnalysisReport]: ...
    async def get_report_by_id(self, report_id: str) -> AnalysisReport | None: ...

class DecisionStore(Protocol):
    async def add(self, value: TeacherDecision) -> None: ...
    async def for_report(self, report_id: str) -> list[TeacherDecision]: ...

class JobService(Protocol):
    async def submit(self, submission_id: str, analyzer_name: str, context: AnalysisContext, *,
                     requested_by: str, idempotency_key: str) -> JobRequestResult: ...
    async def get_error(self, job_id: str) -> JobError | None: ...
    async def cancel(self, job_id: str) -> AnalysisJob: ...

@dataclass(frozen=True, slots=True)
class ApiRuntime:
    submissions: SubmissionStore
    jobs: JobStore
    service: JobService
    auth: TokenAuthAdapter
    assignments: Mapping[str, Assignment]
    check_database: Callable[[], Awaitable[None]] | None = None
    executor_ready: Callable[[], bool] | None = None
    decisions: DecisionStore | None = None

    @property
    def access(self) -> AccessService:
        return AccessService(self.submissions, self.jobs, self.jobs)

router = APIRouter()
bearer = HTTPBearer(auto_error=False)

def get_runtime(request: Request) -> ApiRuntime:
    runtime = cast(ApiRuntime, request.app.state.runtime)
    admission = request.method == "POST" and not request.url.path.endswith("/cancel")
    if admission and runtime.executor_ready is not None and not runtime.executor_ready():
        raise HTTPException(503, "Сервис не готов принимать задания")
    return runtime

Runtime = Annotated[ApiRuntime, Depends(get_runtime)]

def get_principal(
    runtime: Runtime, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    try:
        return runtime.auth.authenticate(None if credentials is None else credentials.scheme + " " + credentials.credentials)
    except AuthenticationError:
        raise HTTPException(401, "Требуется действительный токен", headers={"WWW-Authenticate": "Bearer"}) from None

User = Annotated[Principal, Depends(get_principal)]

@router.post("/submissions", response_model=SubmissionResponse, status_code=201)
async def submit_submission(payload: SubmissionRequest, response: Response, runtime: Runtime, principal: User) -> SubmissionResponse:
    value = payload.to_domain()
    await runtime.access.check_submission_input(principal, value)
    if value.assignment_id not in runtime.assignments:
        raise HTTPException(422, "Неизвестное задание")
    try:
        accepted = await runtime.submissions.accept(value)
    except SubmissionError:
        await runtime.access.submission(principal, value.submission_id)
        raise
    if accepted.status == "duplicate":
        response.status_code = 200
    return SubmissionResponse(status=accepted.status, submission_id=value.submission_id, submission_hash=accepted.content_hash)

@router.post("/submissions/{submission_id}/analysis", response_model=AnalysisResponse, status_code=202)
async def analyze_submission(
    submission_id: str, payload: AnalysisRequest, runtime: Runtime, principal: User,
    idempotency_key: Annotated[str, Header(min_length=1, pattern=r"\S")],
) -> AnalysisResponse:
    value = await runtime.access.submission(principal, submission_id)
    assignment = runtime.assignments.get(value.assignment_id)
    if assignment is None:
        raise HTTPException(422, "Неизвестное задание")
    context = AnalysisContext(assignment, mode=payload.mode, config_version=payload.config_version)
    result = await runtime.service.submit(submission_id, payload.analyzer_id, context,
                                          requested_by=principal.principal_id, idempotency_key=idempotency_key)
    return AnalysisResponse(**asdict(result.job), error=await runtime.service.get_error(result.job.job_id), created=result.created)

@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str, runtime: Runtime, principal: User) -> JobResponse:
    job = await runtime.access.job(principal, job_id)
    return JobResponse.from_job(job, await runtime.service.get_error(job_id))

@router.get("/submissions/{submission_id}/reports", response_model=list[AnalysisReport])
async def get_reports(submission_id: str, runtime: Runtime, principal: User) -> list[AnalysisReport]:
    await runtime.access.submission(principal, submission_id)
    return await runtime.jobs.reports_for_submission(submission_id)

@router.post("/jobs/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(job_id: str, runtime: Runtime, principal: User) -> JobResponse:
    await runtime.access.job(principal, job_id)
    job = await runtime.service.cancel(job_id)
    return JobResponse.from_job(job, await runtime.service.get_error(job_id))

@router.post("/reports/{report_id}/decisions", response_model=TeacherDecision, status_code=201)
async def create_decision(report_id: str, payload: DecisionRequest, runtime: Runtime, principal: User) -> TeacherDecision:
    await runtime.access.report(principal, report_id, write=True)
    if runtime.decisions is None:
        raise HTTPException(503, "Хранилище решений недоступно")
    decision = TeacherDecision(str(uuid4()), report_id, principal.principal_id,
                               DecisionOutcome(payload.outcome), payload.rationale)
    await runtime.decisions.add(decision)
    return decision

@router.get("/reports/{report_id}/decisions", response_model=list[TeacherDecision])
async def get_decisions(report_id: str, runtime: Runtime, principal: User) -> list[TeacherDecision]:
    await runtime.access.report(principal, report_id)
    if runtime.decisions is None:
        raise HTTPException(503, "Хранилище решений недоступно")
    return await runtime.decisions.for_report(report_id)