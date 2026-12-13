import asyncio
from dataclasses import replace

import pytest

from school_lab.api.access import AccessService, ObjectNotFoundError
from school_lab.api.auth import Principal
from school_lab.hashing import stable_hash, submission_hash
from school_lab.jobs.models import AnalysisJob
from school_lab.parser import parse_submission

class Reader:
    def __init__(self, values):
        self.values = values

    async def get(self, identifier):
        return self.values.get(identifier)

@pytest.fixture
def access(raw: dict, context):
    value = parse_submission(raw)
    job = AnalysisJob("job-1", value.submission_id, submission_hash(value), "length", stable_hash(context.config_payload()))
    return AccessService(Reader({value.submission_id: value}), Reader({job.job_id: job})), value, job

@pytest.mark.parametrize("principal", [
    Principal(principal_id="student-user", role="student", student_id="student-100"),
    Principal(principal_id="teacher-user", role="teacher", assignment_ids=("assignment-01",)),
])
def test_owner_and_teacher_of_assignment_can_access_submission_and_job(access, principal: Principal) -> None:
    async def scenario() -> None:
        service, value, job = access
        assert await service.submission(principal, value.submission_id) == value
        assert await service.job(principal, job.job_id) == job

    asyncio.run(scenario())

@pytest.mark.parametrize("principal", [
    Principal(principal_id="student-user", role="student", student_id="other-student"),
    Principal(principal_id="teacher-user", role="teacher", assignment_ids=("other-assignment",)),
])
def test_foreign_and_missing_objects_have_indistinguishable_errors(access, principal: Principal) -> None:
    async def scenario() -> None:
        service, value, job = access
        messages = []
        for lookup, identifier in [
            (service.submission, value.submission_id), (service.submission, "missing"),
            (service.job, job.job_id), (service.job, "missing"),
        ]:
            with pytest.raises(ObjectNotFoundError) as error:
                await lookup(principal, identifier)
            messages.append(str(error.value))
        assert messages == ["Объект не найден"] * 4

    asyncio.run(scenario())

def test_claimed_student_id_cannot_change_existing_owner(access) -> None:
    async def scenario() -> None:
        service, value, _ = access
        attacker = Principal(principal_id="attacker", role="student", student_id="other-student")
        forged = replace(value, student_id=attacker.student_id)
        with pytest.raises(ObjectNotFoundError):
            await service.check_submission_input(attacker, forged)
        with pytest.raises(ObjectNotFoundError):
            await service.check_submission_input(attacker, value)

    asyncio.run(scenario())

def test_teacher_cannot_replace_assignment_id_to_gain_access(access) -> None:
    async def scenario() -> None:
        service, value, _ = access
        teacher = Principal(principal_id="teacher", role="teacher", assignment_ids=("other-assignment",))
        with pytest.raises(ObjectNotFoundError):
            await service.check_submission_input(teacher, replace(value, assignment_id="other-assignment"))

    asyncio.run(scenario())

def test_student_can_submit_new_own_version_but_not_someone_elses(access) -> None:
    async def scenario() -> None:
        service, value, _ = access
        student = Principal(principal_id="student", role="student", student_id=value.student_id)
        await service.check_submission_input(student, replace(value, submission_id="new-version"))
        with pytest.raises(ObjectNotFoundError):
            await service.check_submission_input(student, replace(value, submission_id="other-version", student_id="other"))

    asyncio.run(scenario())

def test_job_with_missing_submission_is_hidden(access) -> None:
    async def scenario() -> None:
        service, value, job = access
        principal = Principal(principal_id="student", role="student", student_id=value.student_id)
        service.submissions = Reader({})
        with pytest.raises(ObjectNotFoundError):
            await service.job(principal, job.job_id)

    asyncio.run(scenario())