import json
import secrets

import pytest

from school_lab.api.auth import AuthenticationError, Principal, TokenAuthAdapter

@pytest.fixture
def student() -> Principal:
    return Principal(principal_id="user-1", role="student", student_id="student-100")

def test_opaque_token_selects_configured_principal_and_bindings_are_copied(student: Principal) -> None:
    token = secrets.token_urlsafe(24)
    bindings = {token: student}
    auth = TokenAuthAdapter(bindings)
    bindings.clear()
    assert auth.authenticate("Bearer " + token) == student
    assert auth.authenticate("bearer " + token) == student
    with pytest.raises(AuthenticationError):
        auth.authenticate("Bearer student-100")
    with pytest.raises(ValueError):
        student.role = "teacher"

@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer unknown", "Basic unknown", "Bearer unknown extra"])
def test_missing_unknown_and_malformed_tokens_have_same_error(student: Principal, header: str | None) -> None:
    auth = TokenAuthAdapter({secrets.token_urlsafe(24): student})
    with pytest.raises(AuthenticationError) as error:
        auth.authenticate(header)
    assert str(error.value) == "Требуется действительный токен"

def test_local_configuration_loads_student_and_teacher(tmp_path, student: Principal) -> None:
    student_token, teacher_token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    teacher = Principal(principal_id="user-2", role="teacher", assignment_ids=("assignment-01",))
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"credentials": [
        {"token": student_token, "principal": student.model_dump(mode="json")},
        {"token": teacher_token, "principal": teacher.model_dump(mode="json")},
    ]}), encoding="utf-8")
    auth = TokenAuthAdapter.from_file(path)
    assert auth.authenticate("Bearer " + student_token) == student
    assert auth.authenticate("Bearer " + teacher_token) == teacher

@pytest.mark.parametrize("changes", [
    {"role": "admin"}, {"student_id": None}, {"assignment_ids": ("assignment-01",)},
    {"principal_id": " "}, {"role": "teacher", "student_id": None},
    {"role": "teacher", "assignment_ids": ("assignment-01",)},
])
def test_invalid_role_configuration_is_rejected(student: Principal, changes: dict) -> None:
    with pytest.raises(ValueError):
        Principal(**{**student.model_dump(), **changes})

@pytest.mark.parametrize("kind", ["duplicate", "empty", "bad_role", "extra_field", "malformed"])
def test_invalid_local_configuration_does_not_expose_token(tmp_path, student: Principal, kind: str) -> None:
    token = secrets.token_urlsafe(24)
    binding = {"token": token, "principal": student.model_dump(mode="json")}
    config = {"credentials": [binding]}
    if kind == "duplicate":
        config["credentials"].append(binding)
    elif kind == "empty":
        config["credentials"] = []
    elif kind == "bad_role":
        binding["principal"]["role"] = "admin"
    elif kind == "extra_field":
        binding["principal"]["extra"] = token
    path = tmp_path / "auth.json"
    path.write_text("{" + token if kind == "malformed" else json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        TokenAuthAdapter.from_file(path)
    assert token not in str(error.value)
    assert str(error.value) == "Некорректная конфигурация аутентификации"

@pytest.mark.parametrize("token", ["", "contains space", "line\nbreak"])
def test_tokens_with_whitespace_are_rejected(student: Principal, token: str) -> None:
    with pytest.raises(ValueError):
        TokenAuthAdapter({token: student})