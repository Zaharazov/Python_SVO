from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(pattern=r"\S")]

class Principal(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    principal_id: Identifier
    role: Literal["student", "teacher"]
    student_id: Identifier | None = None
    assignment_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def check_role(self) -> Self:
        if self.role == "student":
            if self.student_id is None or self.assignment_ids:
                raise ValueError("Student требует student_id без списка заданий teacher")
        elif self.student_id is not None or not self.assignment_ids:
            raise ValueError("Teacher требует список заданий без student_id")
        return self

class AuthenticationError(Exception):
    pass

class _Binding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    token: SecretStr = Field(repr=False)
    principal: Principal

class _AuthConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    credentials: tuple[_Binding, ...]

class TokenAuthAdapter:
    def __init__(self, bindings: Mapping[str, Principal]) -> None:
        if not bindings:
            raise ValueError("Конфигурация аутентификации пуста")
        self._tokens = dict(bindings)
        for token, principal in self._tokens.items():
            if not token or any(char.isspace() for char in token) or not isinstance(principal, Principal):
                raise ValueError("Некорректная конфигурация аутентификации")

    @classmethod
    def from_file(cls, path: Path) -> "TokenAuthAdapter":
        try:
            config = _AuthConfig.model_validate_json(path.read_text(encoding="utf-8"), strict=True)
            bindings = {}
            for entry in config.credentials:
                token = entry.token.get_secret_value()
                if token in bindings:
                    raise ValueError("Повтор токена")
                bindings[token] = entry.principal
            return cls(bindings)
        except ValueError:
            raise ValueError("Некорректная конфигурация аутентификации") from None

    def authenticate(self, authorization: str | None) -> Principal:
        parts = [] if authorization is None else authorization.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise AuthenticationError("Требуется действительный токен")
        principal = self._tokens.get(parts[1])
        if principal is None:
            raise AuthenticationError("Требуется действительный токен")
        return principal