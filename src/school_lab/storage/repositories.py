from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..analyzers import validate_report
from ..errors import AnalysisFailure, ErrorCode, SubmissionError
from ..hashing import stable_hash, submission_hash
from ..jobs.models import AnalysisAttempt, AnalysisJob, JobStatus
from ..jobs.executor import QueueFullError
from ..jobs.repository import JobError
from ..jobs.requests import JobRequestResult
from ..models import AnalysisContext, AnalysisReport, Submission, TeacherDecision
from ..services import Acceptance
from .models import AnalysisAttemptRow, AnalysisJobRow, AnalysisReportRow, SubmissionRow, TeacherDecisionRow
from .serialization import (
    context_from_row, job_from_row, job_to_row, report_from_row, report_to_row,
    submission_from_row, submission_to_row,
)

class PostgresSubmissionRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def get(self, submission_id: str) -> Submission | None:
        async with self.sessions() as session:
            row = await session.get(SubmissionRow, submission_id)
            return None if row is None else submission_from_row(row)

    async def accept(self, value: Submission) -> Acceptance:
        digest = submission_hash(value)
        async with self.sessions.begin() as session:
            previous = await session.get(SubmissionRow, value.submission_id)
            if previous is not None:
                original = submission_from_row(previous)
                if previous.submission_hash != digest:
                    raise SubmissionError(ErrorCode.CONFLICT, "submission_id", "Для новой версии требуется новый ID")
                return Acceptance("duplicate", original, digest)
            session.add(submission_to_row(value))
        return Acceptance("accepted", value, digest)

class PostgresJobRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def request(
        self, submission_id: str, analyzer_id: str, context: AnalysisContext, *,
        requested_by: str, idempotency_key: str, allow_create: bool = True,
    ) -> JobRequestResult:
        if not requested_by.strip() or not idempotency_key.strip():
            raise ValueError("Пользователь и ключ идемпотентности обязательны")
        config_hash = stable_hash(context.config_payload())
        async with self.sessions.begin() as session:
            submission = await session.get(SubmissionRow, submission_id, with_for_update=True)
            if submission is None:
                raise KeyError(submission_id)
            value = submission_from_row(submission)
            if value.assignment_id != context.assignment.assignment_id:
                raise AnalysisFailure("Требуется контекст соответствующего задания")
            previous = await session.scalar(select(AnalysisJobRow).where(
                AnalysisJobRow.requested_by == requested_by, AnalysisJobRow.idempotency_key == idempotency_key,
            ))
            if previous is not None:
                if (previous.submission_hash, previous.analyzer_id, previous.config_hash) != (
                    submission.submission_hash, analyzer_id, config_hash,
                ):
                    raise SubmissionError(ErrorCode.CONFLICT, "idempotency_key", "Ключ уже использован для другой нагрузки")
                return JobRequestResult(job_from_row(previous), False)
            if not allow_create:
                raise QueueFullError("Очередь анализа заполнена")
            last_attempt = await session.scalar(select(func.max(AnalysisJobRow.attempt_no)).where(
                AnalysisJobRow.submission_id == submission_id,
                AnalysisJobRow.submission_hash == submission.submission_hash,
                AnalysisJobRow.analyzer_id == analyzer_id, AnalysisJobRow.config_hash == config_hash,
            ))
            job = AnalysisJob(
                job_id=str(uuid4()), submission_id=submission_id, submission_hash=submission.submission_hash,
                analyzer_id=analyzer_id, config_hash=config_hash, attempt_no=(last_attempt or 0) + 1,
            )
            session.add(job_to_row(job, context, requested_by=requested_by, idempotency_key=idempotency_key))
        return JobRequestResult(job, True)

    async def get(self, job_id: str) -> AnalysisJob | None:
        async with self.sessions() as session:
            row = await session.get(AnalysisJobRow, job_id)
            return None if row is None else job_from_row(row)

    async def add(
        self, job: AnalysisJob, context: AnalysisContext, *, requested_by: str, idempotency_key: str,
    ) -> None:
        if job.status != JobStatus.PENDING:
            raise ValueError("Добавить можно только pending-задание")
        row = job_to_row(job, context, requested_by=requested_by, idempotency_key=idempotency_key)
        async with self.sessions.begin() as session:
            submission = await session.get(SubmissionRow, job.submission_id)
            if submission is None:
                raise KeyError(job.submission_id)
            value = submission_from_row(submission)
            if submission.submission_hash != job.submission_hash or value.assignment_id != context.assignment.assignment_id:
                raise ValueError("Задание не соответствует сохранённой сдаче")
            session.add(row)

    async def _locked(self, session: AsyncSession, job_id: str) -> AnalysisJobRow:
        row = await session.scalar(select(AnalysisJobRow).where(AnalysisJobRow.job_id == job_id).with_for_update())
        if row is None:
            raise KeyError(job_id)
        return row

    @staticmethod
    def _apply(row: AnalysisJobRow, job: AnalysisJob) -> None:
        row.status = job.status
        row.started_at = job.started_at
        row.finished_at = job.finished_at

    @staticmethod
    async def _close_attempts(
        session: AsyncSession, job: AnalysisJob, error: JobError | None = None,
    ) -> None:
        rows = await session.scalars(select(AnalysisAttemptRow).where(
            AnalysisAttemptRow.job_id == job.job_id, AnalysisAttemptRow.status == JobStatus.RUNNING,
        ))
        for row in rows:
            row.status = job.status
            row.finished_at = job.finished_at
            if error is not None:
                row.error_code, row.error_message = error.code, error.message

    async def begin_attempt(self, job_id: str, attempt_no: int) -> bool:
        if type(attempt_no) is not int or attempt_no < 1:
            raise ValueError("Номер попытки должен быть положительным целым числом")
        async with self.sessions.begin() as session:
            job = await self._locked(session, job_id)
            if job.status != JobStatus.RUNNING:
                return False
            previous = await session.scalar(select(AnalysisAttemptRow).where(
                AnalysisAttemptRow.job_id == job_id,
            ).order_by(AnalysisAttemptRow.attempt_no.desc()).limit(1))
            expected = 1 if previous is None else previous.attempt_no + 1
            if attempt_no != expected or (previous is not None and previous.status == JobStatus.RUNNING):
                raise ValueError("Предыдущая попытка не завершена либо нарушена нумерация")
            session.add(AnalysisAttemptRow(
                job_id=job_id, attempt_no=attempt_no, status=JobStatus.RUNNING, started_at=datetime.now(UTC),
            ))
        return True

    async def fail_attempt(self, job_id: str, attempt_no: int, error: JobError) -> None:
        async with self.sessions.begin() as session:
            await self._locked(session, job_id)
            row = await session.get(AnalysisAttemptRow, (job_id, attempt_no))
            if row is None:
                raise KeyError((job_id, attempt_no))
            if row.status == JobStatus.RUNNING:
                row.status = JobStatus.FAILED
                row.finished_at = datetime.now(UTC)
                row.error_code, row.error_message = error.code, error.message

    async def attempts(self, job_id: str) -> list[AnalysisAttempt]:
        async with self.sessions() as session:
            if await session.get(AnalysisJobRow, job_id) is None:
                raise KeyError(job_id)
            rows = await session.scalars(select(AnalysisAttemptRow).where(
                AnalysisAttemptRow.job_id == job_id,
            ).order_by(AnalysisAttemptRow.attempt_no))
            return [AnalysisAttempt(
                row.job_id, row.attempt_no, row.status, row.started_at, row.finished_at,
                row.error_code, row.error_message,
            ) for row in rows]

    async def transition(self, job_id: str, status: JobStatus, *, at: datetime | None = None) -> AnalysisJob:
        if status == JobStatus.SUCCEEDED:
            raise ValueError("Для succeeded требуется complete() с отчётом")
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = job_from_row(row).transition(status, at=at)
            self._apply(row, job)
            if status not in (JobStatus.PENDING, JobStatus.RUNNING):
                await self._close_attempts(session, job)
        return job

    async def complete(self, job_id: str, report: AnalysisReport) -> AnalysisJob:
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = await self._complete(session, row, report)
        return job

    async def _complete(self, session: AsyncSession, row: AnalysisJobRow, report: AnalysisReport) -> AnalysisJob:
        original = job_from_row(row)
        if original.status == JobStatus.SUCCEEDED:
            if await session.get(AnalysisReportRow, row.job_id) is None:
                raise AnalysisFailure("Успешное задание не содержит сохранённого отчёта")
            return original
        submission = await session.get(SubmissionRow, row.submission_id)
        if submission is None:
            raise KeyError(row.submission_id)
        validate_report(report, submission_from_row(submission), context_from_row(row))
        if (report.submission_hash, report.analyzer_id, report.config_hash) != (
            original.submission_hash, original.analyzer_id, original.config_hash,
        ):
            raise ValueError("Отчёт не соответствует заданию")
        job = original.transition(JobStatus.SUCCEEDED)
        self._apply(row, job)
        await self._close_attempts(session, job)
        session.add(report_to_row(row.job_id, report))
        return job

    async def complete_if_running(self, job_id: str, report: AnalysisReport) -> AnalysisJob:
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            if row.status not in (JobStatus.RUNNING, JobStatus.SUCCEEDED):
                return job_from_row(row)
            return await self._complete(session, row, report)

    async def start(self, job_id: str) -> AnalysisJob:
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = job_from_row(row)
            if job.status == JobStatus.PENDING:
                job = job.transition(JobStatus.RUNNING)
                self._apply(row, job)
        return job

    async def stop(self, job_id: str, status: JobStatus, error: JobError | None = None) -> AnalysisJob:
        if status not in (JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.TIMED_OUT):
            raise ValueError("Недопустимый статус остановки")
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = job_from_row(row)
            if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
                job = job.transition(status)
                self._apply(row, job)
                if error is not None:
                    row.error_code, row.error_message = error.code, error.message
                await self._close_attempts(session, job, error)
        return job

    async def get_context(self, job_id: str) -> AnalysisContext:
        async with self.sessions() as session:
            row = await session.get(AnalysisJobRow, job_id)
            if row is None:
                raise KeyError(job_id)
            return context_from_row(row)

    async def record_execution_error(self, job_id: str, error: JobError) -> AnalysisJob:
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = job_from_row(row)
            if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
                status = JobStatus.CANCELLED if job.status == JobStatus.PENDING else JobStatus.FAILED
                job = job.transition(status)
                self._apply(row, job)
                row.error_code, row.error_message = error.code, error.message
                await self._close_attempts(session, job, error)
        return job

    async def recover_interrupted(self) -> list[AnalysisJob]:
        recovered = []
        async with self.sessions.begin() as session:
            rows = await session.scalars(select(AnalysisJobRow).where(
                AnalysisJobRow.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            ).with_for_update())
            for row in rows:
                status = JobStatus.CANCELLED if row.status == JobStatus.PENDING else JobStatus.FAILED
                self._apply(row, job_from_row(row).transition(status))
                row.error_code = "interrupted"
                row.error_message = "Попытка прервана перезапуском; повторите анализ с новым ключом"
                await self._close_attempts(session, job_from_row(row), JobError(row.error_code, row.error_message))
                recovered.append(job_from_row(row))
        return recovered

    async def fail(self, job_id: str, status: JobStatus, error: JobError) -> AnalysisJob:
        if status not in (JobStatus.FAILED, JobStatus.TIMED_OUT):
            raise ValueError("Ошибка требует статуса failed или timed_out")
        async with self.sessions.begin() as session:
            row = await self._locked(session, job_id)
            job = job_from_row(row).transition(status)
            self._apply(row, job)
            row.error_code, row.error_message = error.code, error.message
            await self._close_attempts(session, job, error)
        return job

    async def get_report(self, job_id: str) -> AnalysisReport | None:
        async with self.sessions() as session:
            row = await session.get(AnalysisReportRow, job_id)
            return None if row is None else report_from_row(row)

    async def get_report_by_id(self, report_id: str) -> AnalysisReport | None:
        async with self.sessions() as session:
            row = await session.scalar(select(AnalysisReportRow).where(AnalysisReportRow.report_id == report_id))
            return None if row is None else report_from_row(row)

    async def get_error(self, job_id: str) -> JobError | None:
        async with self.sessions() as session:
            row = await session.get(AnalysisJobRow, job_id)
            if row is None or row.error_code is None:
                return None
            return JobError(row.error_code, row.error_message or "")

    async def reports_for_submission(self, submission_id: str) -> list[AnalysisReport]:
        statement = select(AnalysisReportRow).join(AnalysisJobRow).where(
            AnalysisJobRow.submission_id == submission_id,
        ).order_by(AnalysisReportRow.created_at, AnalysisReportRow.report_id)
        async with self.sessions() as session:
            return [report_from_row(row) for row in await session.scalars(statement)]

class PostgresDecisionRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @staticmethod
    def _value(row: TeacherDecisionRow) -> TeacherDecision:
        return TeacherDecision(row.decision_id, row.report_id, row.teacher_id,
                               row.outcome, row.rationale, row.created_at)

    async def add(self, value: TeacherDecision) -> None:
        async with self.sessions.begin() as session:
            report = await session.scalar(select(AnalysisReportRow).where(AnalysisReportRow.report_id == value.report_id))
            if report is None:
                raise KeyError(value.report_id)
            session.add(TeacherDecisionRow(
                decision_id=value.decision_id, report_id=value.report_id, teacher_id=value.teacher_id,
                outcome=value.outcome, rationale=value.rationale, created_at=value.created_at,
            ))

    async def get(self, decision_id: str) -> TeacherDecision | None:
        async with self.sessions() as session:
            row = await session.get(TeacherDecisionRow, decision_id)
            return None if row is None else self._value(row)

    async def for_report(self, report_id: str) -> list[TeacherDecision]:
        async with self.sessions() as session:
            rows = await session.scalars(select(TeacherDecisionRow).where(
                TeacherDecisionRow.report_id == report_id,
            ).order_by(TeacherDecisionRow.created_at, TeacherDecisionRow.decision_id))
            return [self._value(row) for row in rows]