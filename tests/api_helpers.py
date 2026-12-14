import secrets
from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient

from school_lab.api.app import create_app
from school_lab.api.auth import Principal, TokenAuthAdapter
from school_lab.api.routes import ApiRuntime
from school_lab.errors import AnalysisFailure, ErrorCode, SubmissionError
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.models import AnalysisJob, JobStatus
from school_lab.jobs.repository import InMemoryJobRepository
from school_lab.jobs.requests import JobRequestResult
from school_lab.services import Acceptance

def auth_configuration():
    tokens = {name: secrets.token_urlsafe(24) for name in ("student", "other", "teacher", "other_teacher")}
    auth = TokenAuthAdapter({
        tokens["student"]: Principal(principal_id="user-1", role="student", student_id="student-100"),
        tokens["other"]: Principal(principal_id="user-2", role="student", student_id="student-200"),
        tokens["teacher"]: Principal(principal_id="user-3", role="teacher", assignment_ids=("assignment-01",)),
        tokens["other_teacher"]: Principal(principal_id="user-4", role="teacher", assignment_ids=("other",)),
    })
    return auth, {name: {"Authorization": "Bearer " + token} for name, token in tokens.items()}

@asynccontextmanager
async def api_client(runtime):
    @asynccontextmanager
    async def factory():
        yield runtime

    app = create_app(runtime_factory=factory)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, app

class MemorySubmissions:
    def __init__(self):
        self.values = {}

    async def get(self, identifier):
        return self.values.get(identifier)

    async def accept(self, value):
        previous = self.values.get(value.submission_id)
        if previous is not None and previous != value:
            raise SubmissionError(ErrorCode.CONFLICT, "submission_id", "Для новой версии требуется новый ID")
        self.values[value.submission_id] = value
        return Acceptance("duplicate" if previous is not None else "accepted", value, submission_hash(value))

class MemoryJobs:
    ready = True

    def __init__(self, submissions):
        self.store = InMemoryJobRepository()
        self.submissions = submissions
        self.keys = {}

    async def get(self, identifier):
        return self.store.get(identifier)

    async def submit(self, identifier, analyzer, context, *, requested_by, idempotency_key):
        if analyzer not in ("length", "template"):
            raise AnalysisFailure("Неизвестный анализатор")
        value = await self.submissions.get(identifier)
        digest, config = submission_hash(value), stable_hash(context.config_payload())
        key = (requested_by, idempotency_key)
        if key in self.keys:
            job = self.store.get(self.keys[key])
            if (job.submission_hash, job.analyzer_id, job.config_hash) != (digest, analyzer, config):
                raise SubmissionError(ErrorCode.CONFLICT, "idempotency_key", "Ключ уже использован для другой нагрузки")
            return JobRequestResult(job, False)
        job = AnalysisJob(f"job-{len(self.keys)}", identifier, digest, analyzer, config)
        self.store.add(job)
        self.keys[key] = job.job_id
        return JobRequestResult(job, True)

    async def get_error(self, identifier):
        return self.store.get_error(identifier)

    async def cancel(self, identifier):
        job = self.store.get(identifier)
        return self.store.transition(identifier, JobStatus.CANCELLED) if job.status in (JobStatus.PENDING, JobStatus.RUNNING) else job

    async def reports_for_submission(self, identifier):
        reports = [self.store.get_report(job_id) for job_id in self.keys.values()]
        return [r for r in reports if r is not None and r.submission_id == identifier]

    async def get_report_by_id(self, report_id):
        for job_id in self.keys.values():
            report = self.store.get_report(job_id)
            if report is not None and report.report_id == report_id:
                return report
        return None

class MemoryDecisions:
    def __init__(self):
        self.values = []

    async def add(self, value):
        self.values.append(value)

    async def for_report(self, report_id):
        return sorted((v for v in self.values if v.report_id == report_id), key=lambda v: (v.created_at, v.decision_id))

def memory_runtime(context):
    auth, headers = auth_configuration()
    submissions = MemorySubmissions()
    jobs = MemoryJobs(submissions)
    return ApiRuntime(submissions, jobs, jobs, auth, {context.assignment.assignment_id: context.assignment},
                      decisions=MemoryDecisions()), headers