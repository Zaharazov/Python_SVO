from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..errors import ErrorCode, SubmissionError
from ..parser import decode_json
from .models import Identifier

class AnalyzerConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    method: Literal["token-jaccard"]
    implementation_version: Literal["1"]
    shingle_size: int = Field(gt=0)
    drop_comments: bool
    drop_service_tokens: bool
    normalize_names: bool
    template_policy: Literal["exact-line-windows-v1"]
    syntax_error_policy: Literal["invalid_source"]
    empty_union_score: None
    same_assignment_only: bool
    exclude_same_student: bool
    top_k: int = Field(gt=0)
    evidence_limit: int = Field(default=3, ge=0)

    @field_validator("drop_comments", "drop_service_tokens", "same_assignment_only", "exclude_same_student")
    @classmethod
    def require_enabled(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Отключение этого правила не поддерживается")
        return value

    @field_validator("normalize_names")
    @classmethod
    def require_disabled(cls, value: bool) -> bool:
        if value:
            raise ValueError("Нормализация имён не поддерживается token baseline")
        return value

class Template(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    template_id: Identifier
    version: Identifier
    source: Identifier
    matching: Literal["exact_lines"]
    origin: Identifier

class Assignment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    assignment_id: Identifier
    title: Identifier
    requirements: tuple[Identifier, ...]
    templates: tuple[Template, ...]

    @field_validator("requirements", "templates", mode="before")
    @classmethod
    def convert_arrays(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def unique_templates(self) -> Self:
        keys = [(t.template_id, t.version) for t in self.templates]
        if len(keys) != len(set(keys)):
            raise ValueError("Повтор идентификатора и версии шаблона")
        return self

class AssignmentCatalog(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    schema_version: int
    assignments: tuple[Assignment, ...]

    @field_validator("schema_version")
    @classmethod
    def supported_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("Поддерживается версия каталога 1")
        return value

    @field_validator("assignments", mode="before")
    @classmethod
    def convert_array(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def unique_assignments(self) -> Self:
        keys = [a.assignment_id for a in self.assignments]
        if len(keys) != len(set(keys)):
            raise ValueError("Повтор assignment_id")
        return self

    def get_assignment(self, assignment_id: str) -> Assignment:
        for assignment in self.assignments:
            if assignment.assignment_id == assignment_id:
                return assignment
        raise SubmissionError(ErrorCode.SCHEMA_ERROR, "assignment_id", f"Неизвестное задание: {assignment_id}")

    def get_template(
        self, assignment_id: str, template_id: str | None, version: str | None,
    ) -> Template | None:
        assignment = self.get_assignment(assignment_id)
        if template_id is None and version is None:
            return None
        if template_id is None or version is None:
            raise SubmissionError(ErrorCode.SCHEMA_ERROR, "template_id/template_version", "Нужны идентификатор и версия шаблона")
        for template in assignment.templates:
            if (template.template_id, template.version) == (template_id, version):
                return template
        raise SubmissionError(ErrorCode.SCHEMA_ERROR, "template_id/template_version", f"Неизвестный шаблон задания {assignment_id}: {template_id}, версия {version}")

def load_config(path: Path) -> AnalyzerConfig:
    return AnalyzerConfig.model_validate(decode_json(path.read_text(encoding="utf-8")))

def load_assignments(path: Path) -> AssignmentCatalog:
    return AssignmentCatalog.model_validate(decode_json(path.read_text(encoding="utf-8")))