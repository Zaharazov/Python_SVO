import json
from pathlib import Path

import pytest

from school_lab.app import DemoApplication, build_application
from school_lab.importer import import_source
from school_lab.models import AnalysisContext
from school_lab.sources import InMemorySource, JSONLSource

@pytest.fixture
def application() -> DemoApplication:
    return build_application()

def test_import_and_analysis_work_end_to_end(
    application: DemoApplication, context: AnalysisContext, public_lines: list[str]
) -> None:
    records = [json.loads(line) for line in public_lines]
    first = import_source(InMemorySource(records), application.adapter)
    second = import_source(InMemorySource(records), application.adapter)
    assert len(first.accepted) == 12 and not first.errors
    assert len(second.duplicate) == 12 and not second.accepted and not second.errors

    for submission_id in first.accepted:
        original = application.repository.get(submission_id)
        for name in ("length", "template"):
            report = application.analysis_service.run(submission_id, name, context)
            assert report.analyzer_id == name
            assert report.submission_id == submission_id
            assert application.repository.get(submission_id) == original

def test_in_memory_source_replaces_file_source(public_lines: list[str], tmp_path: Path) -> None:
    path = tmp_path / "submissions.jsonl"
    path.write_text("\n".join(public_lines) + "\n", encoding="utf-8")

    from_file = import_source(JSONLSource(path), build_application().adapter)
    from_memory = import_source(
        InMemorySource([json.loads(line) for line in public_lines]), build_application().adapter
    )

    assert from_file == from_memory

def test_applications_do_not_share_state(public_lines: list[str]) -> None:
    first = build_application()
    second = build_application()

    import_source(InMemorySource([json.loads(line) for line in public_lines]), first.adapter)

    assert len(first.repository) == 12
    assert len(second.repository) == 0