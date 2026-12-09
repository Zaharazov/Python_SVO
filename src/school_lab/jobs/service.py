from uuid import uuid4

from ..errors import AnalysisFailure
from ..hashing import stable_hash, submission_hash
from ..models import AnalysisContext, AnalysisReport
from ..registry import AnalyzerRegistry
from ..repositories import SubmissionRepository
from .executor import JobExecutor
from .models import AnalysisJob
from .repository import JobError

class JobService:
    def __init__(
        self, submissions: SubmissionRepository, registry: AnalyzerRegistry, executor: JobExecutor,
    ) -> None:
        self.submissions = submissions
        self.registry = registry
        self.executor = executor

    def submit(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisJob:
        submission = self.submissions.get(submission_id)
        if submission is None:
            raise AnalysisFailure("Анализ возможен после приёма сдачи")
        if submission.assignment_id != context.assignment.assignment_id:
            raise AnalysisFailure("Требуется контекст соответствующего задания")
        analyzer = self.registry.create(analyzer_name)
        job = AnalysisJob(
            job_id=str(uuid4()), submission_id=submission_id, submission_hash=submission_hash(submission),
            analyzer_id=analyzer.analyzer_id, config_hash=stable_hash(context.config_payload()),
        )
        self.executor.enqueue(job, submission, context)
        return job

    def get(self, job_id: str) -> AnalysisJob:
        job = self.executor.repository.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def get_report(self, job_id: str) -> AnalysisReport | None:
        self.get(job_id)
        return self.executor.repository.get_report(job_id)

    def get_error(self, job_id: str) -> JobError | None:
        self.get(job_id)
        return self.executor.repository.get_error(job_id)

    def cancel(self, job_id: str) -> AnalysisJob:
        return self.executor.cancel(job_id)