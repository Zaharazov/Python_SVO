import copy
import json
from pathlib import Path

import pytest

from school_lab.adapters import SubmissionAdapter
from school_lab.importer import import_source
from school_lab.repositories import InMemorySubmissionRepository
from school_lab.sources import InMemorySource, JSONLSource, SubmissionSource

@pytest.fixture
def records(raw: dict[str, object]) -> list[dict[str, object]]:
    second = copy.deepcopy(raw)
    second["submission_id"] = "sub-101"
    conflict = copy.deepcopy(raw)
    conflict["text"] = "Изменённая работа"
    wrong_type = copy.deepcopy(raw)
    wrong_type["submission_id"] = "sub-102"
    wrong_type["code"] = 123
    return [copy.deepcopy(raw), second, copy.deepcopy(raw), conflict, wrong_type]

@pytest.fixture(params=["memory", "jsonl"])
def source(request: pytest.FixtureRequest, records: list[dict[str, object]], tmp_path: Path) -> SubmissionSource:
    if request.param == "memory":
        return InMemorySource(records)
    path = tmp_path / "submissions.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    return JSONLSource(path)

def test_import_summary_is_the_same_for_both_sources(
    source: SubmissionSource, adapter: SubmissionAdapter, repository: InMemorySubmissionRepository
) -> None:
    summary = import_source(source, adapter)

    assert summary.accepted == ["sub-100", "sub-101"]
    assert summary.duplicate == ["sub-100"]
    assert [(e["line_no"], e["code"], e["field"]) for e in summary.errors] == [
        (4, "conflict", "submission_id"),
        (5, "schema_error", "code"),
    ]
    assert len(repository) == 2
    stored = repository.get("sub-100")
    assert stored is not None and stored.text == "Пояснение"

def test_broken_json_is_reported_and_import_continues(
    adapter: SubmissionAdapter, raw: dict[str, object], tmp_path: Path
) -> None:
    second = copy.deepcopy(raw)
    second["submission_id"] = "sub-101"
    path = tmp_path / "broken.jsonl"
    path.write_text("\n".join([json.dumps(raw), "{broken", json.dumps(second)]) + "\n", encoding="utf-8")
    source = JSONLSource(path)

    summary = import_source(source, adapter)

    assert summary.accepted == ["sub-100", "sub-101"]
    assert [(e["line_no"], e["code"]) for e in summary.errors] == [(2, "invalid_json")]
    assert source.last_closed is True

def test_invalid_example_file_reports_errors_and_continues(
    adapter: SubmissionAdapter, raw: dict[str, object], tmp_path: Path,
) -> None:
    examples = Path(__file__).parent.parent / "data" / "invalid_submissions.jsonl"
    path = tmp_path / "mixed.jsonl"
    lines = examples.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([*lines, json.dumps(raw)]) + "\n", encoding="utf-8")
    summary = import_source(JSONLSource(path), adapter)
    assert summary.accepted == ["sub-100"]
    assert summary.duplicate == []
    assert [(error["line_no"], error["code"], error["field"]) for error in summary.errors] == [
        (1, "invalid_json", "json"),
        (2, "schema_error", "submitted_at"),
        (3, "schema_error", "student_id"),
        (4, "schema_error", "unknown"),
        (5, "schema_error", "code"),
        (6, "schema_error", "assignment_id"),
        (7, "schema_error", "ai_declaration"),
        (8, "unsupported_version", "schema_version"),
    ]