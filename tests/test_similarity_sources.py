import io
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from school_lab.errors import ErrorCode
from school_lab.similarity.models import Submission
from school_lab.similarity.sources import SubmissionSource

@pytest.fixture
def similarity_raw() -> dict[str, object]:
    return {
        "submission_id": "s1",
        "student_id": "alice",
        "assignment_id": "squares",
        "family_id": "family-a",
        "source": "def solve(values):\n    return 0\n",
    }

@pytest.mark.parametrize("source", ["", "# комментарий\n", "def broken(:\n"])
def test_source_is_preserved_without_syntax_validation(
    tmp_path: Path, similarity_raw: dict[str, object], source: str
) -> None:
    similarity_raw["source"] = source
    path = tmp_path / "submissions.jsonl"
    path.write_text(json.dumps(similarity_raw, ensure_ascii=False) + "\n", encoding="utf-8")
    with SubmissionSource(path).open() as records:
        record = next(records)
        assert record.line_no == 1
        assert record.error is None
        assert record.submission is not None
        assert record.submission.source == source

@pytest.mark.parametrize(
    "bad_line,code,field",
    [
        ("{broken", ErrorCode.INVALID_JSON, "json"),
        ("", ErrorCode.INVALID_JSON, "json"),
        ('{"x": 1, "x": 2}', ErrorCode.INVALID_JSON, "x"),
        ('{"source": NaN}', ErrorCode.INVALID_JSON, "json"),
        ("[]", ErrorCode.SCHEMA_ERROR, "submission"),
        ("null", ErrorCode.SCHEMA_ERROR, "submission"),
    ],
)
def test_bad_line_is_reported_and_reading_continues(
    tmp_path: Path, similarity_raw: dict[str, object], bad_line: str,
    code: ErrorCode, field: str,
) -> None:
    path = tmp_path / "submissions.jsonl"
    valid = json.dumps(similarity_raw)
    path.write_text(f"{valid}\n{bad_line}\n{valid}\n", encoding="utf-8")
    with SubmissionSource(path).open() as records:
        result = list(records)
    assert [r.line_no for r in result] == [1, 2, 3]
    assert result[0].submission is not None
    assert result[2].submission is not None
    assert result[1].submission is None
    assert result[1].error is not None
    assert result[1].error.code == code
    assert result[1].error.field == field

@pytest.mark.parametrize(
    "field,value",
    [
        ("submission_id", " "),
        ("student_id", 42),
        ("assignment_id", None),
        ("family_id", ""),
        ("source", 42),
        ("parent_id", False),
        ("template_version", 1),
        ("unknown", "extra"),
    ],
)
def test_invalid_fields_become_schema_errors(
    tmp_path: Path, similarity_raw: dict[str, object], field: str, value: object
) -> None:
    similarity_raw[field] = value
    path = tmp_path / "invalid.jsonl"
    path.write_text(json.dumps(similarity_raw) + "\n", encoding="utf-8")
    with SubmissionSource(path).open() as records:
        record = next(records)
    assert record.submission is None
    assert record.error is not None
    assert record.error.code == ErrorCode.SCHEMA_ERROR
    assert record.error.field == field

@pytest.mark.parametrize("field", ["submission_id", "student_id", "assignment_id", "family_id", "source"])
def test_missing_required_field_is_reported(
    tmp_path: Path, similarity_raw: dict[str, object], field: str
) -> None:
    del similarity_raw[field]
    path = tmp_path / "missing.jsonl"
    path.write_text(json.dumps(similarity_raw) + "\n", encoding="utf-8")
    with SubmissionSource(path).open() as records:
        record = next(records)
    assert record.error is not None
    assert record.error.field == field

@pytest.mark.parametrize("exit_mode", ["early", "complete", "error"])
def test_reading_is_lazy_and_file_is_closed(
    monkeypatch: pytest.MonkeyPatch, similarity_raw: dict[str, object], exit_mode: str
) -> None:
    class TrackedFile(io.StringIO):
        reads = 0

        def __next__(self) -> str:
            self.reads += 1
            return super().__next__()

    stream = TrackedFile((json.dumps(similarity_raw) + "\n") * 2)
    opened = []

    def open_file(*args: object, **kwargs: object) -> TrackedFile:
        opened.append(True)
        return stream

    monkeypatch.setattr(Path, "open", open_file)
    source = SubmissionSource(Path("unused.jsonl"))
    assert not opened
    try:
        with source.open() as records:
            assert stream.reads == 0
            assert next(records).submission is not None
            assert stream.reads == 1
            if exit_mode == "error":
                raise RuntimeError("consumer failed")
            if exit_mode == "complete":
                assert len(list(records)) == 1
    except RuntimeError:
        assert exit_mode == "error"
    assert stream.closed

def test_prepared_corpus_preserves_all_fields() -> None:
    path = Path(__file__).parent.parent / "data" / "lab2_submissions.jsonl"
    expected = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    with SubmissionSource(path).open() as records:
        result = list(records)
    assert len(result) == len(expected) >= 30
    assert all(r.error is None for r in result)
    assert [r.submission.model_dump() for r in result if r.submission is not None] == expected

def test_submission_is_immutable(similarity_raw: dict[str, object]) -> None:
    submission = Submission.model_validate(similarity_raw)
    with pytest.raises(ValidationError):
        submission.source = "changed"

def test_missing_file_raises_io_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        with SubmissionSource(tmp_path / "missing.jsonl").open():
            pass
