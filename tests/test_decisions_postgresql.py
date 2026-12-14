import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from postgres_helpers import get_postgres_url, isolated_storage
from school_lab.models import DecisionOutcome, TeacherDecision
from school_lab.parser import parse_submission
from school_lab.storage.app import build_persistent_application
from school_lab.storage.models import TeacherDecisionRow
from school_lab.storage.repositories import PostgresDecisionRepository

def test_decisions_are_not_generated_by_analyzer_and_history_survives_restart(raw, context) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            async with build_persistent_application(sessions) as app:
                await app.submissions.accept(value)
                job = await app.service.submit(value.submission_id, "length", context,
                                               requested_by="student", idempotency_key="key")
                await asyncio.wait_for(app.service.wait(job.job.job_id), 10)
                report = await app.service.get_report(job.job.job_id)
                repository = PostgresDecisionRepository(sessions)
                assert await repository.for_report(report.report_id) == []
                first = TeacherDecision("decision-1", report.report_id, "teacher-1", DecisionOutcome.NEEDS_CLARIFICATION, "Уточнить подход")
                second = TeacherDecision("decision-2", report.report_id, "teacher-2", DecisionOutcome.POLICY_VIOLATION,
                                         "Обоснование преподавателя", first.created_at + timedelta(seconds=1))
                await repository.add(second)
                await repository.add(first)
                assert await repository.for_report(report.report_id) == [first, second]
                with pytest.raises(IntegrityError):
                    await repository.add(replace(first, rationale="overwrite"))
                assert await repository.get(first.decision_id) == first
                assert await app.service.get_report(job.job.job_id) == report
            async with build_persistent_application(sessions) as reopened:
                history = await PostgresDecisionRepository(sessions).for_report(report.report_id)
                assert history == [first, second]
                assert await reopened.service.get_report(job.job.job_id) == report
            with pytest.raises(KeyError):
                await repository.add(replace(first, decision_id="missing-report", report_id="missing"))
            assert await repository.get("missing-report") is None
            assert await repository.get("missing") is None

    asyncio.run(scenario())

@pytest.mark.parametrize("rationale", ["", " ", "\t\n\r"])
def test_database_rejects_empty_violation_rationale(raw, context, rationale) -> None:
    url = get_postgres_url()

    async def scenario() -> None:
        async with isolated_storage(url) as (sessions, _):
            value = parse_submission(raw)
            async with build_persistent_application(sessions) as app:
                await app.submissions.accept(value)
                job = await app.service.submit(value.submission_id, "length", context,
                                               requested_by="student", idempotency_key="key")
                await asyncio.wait_for(app.service.wait(job.job.job_id), 10)
                report = await app.service.get_report(job.job.job_id)
                decision = TeacherDecision("decision", report.report_id, "teacher", DecisionOutcome.NO_ISSUE, "")
                with pytest.raises(IntegrityError):
                    async with sessions.begin() as session:
                        await session.execute(insert(TeacherDecisionRow).values(
                            decision_id=decision.decision_id, report_id=report.report_id, teacher_id=decision.teacher_id,
                            outcome=DecisionOutcome.POLICY_VIOLATION, rationale=rationale, created_at=decision.created_at,
                        ))
                assert await PostgresDecisionRepository(sessions).for_report(report.report_id) == []

    asyncio.run(scenario())