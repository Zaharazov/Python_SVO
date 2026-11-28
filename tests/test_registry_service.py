import dataclasses

import pytest

from school_lab.adapters import SubmissionAdapter
from school_lab.analysis_service import AnalysisService
from school_lab.analyzers import LengthAnalyzer, TemplateAnalyzer, make_report
from school_lab.errors import AnalysisFailure
from school_lab.models import AnalysisContext, AnalysisReport, Finding, Submission
from school_lab.registry import AnalyzerRegistry
from school_lab.repositories import InMemorySubmissionRepository

class WrongHashAnalyzer:
    analyzer_id = "wrong_hash"
    analyzer_version = "1.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        report = LengthAnalyzer().analyze(submission, context)
        return dataclasses.replace(report, submission_hash="0" * 64)

class NoteAnalyzer:
    analyzer_id = "note"
    analyzer_version = "1.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        finding = Finding("rubric_feedback", None, (), "Дополнительная проверка")
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, (finding,))

@pytest.fixture
def registry() -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    return registry

@pytest.fixture
def analysis(
    repository: InMemorySubmissionRepository,
    registry: AnalyzerRegistry,
    adapter: SubmissionAdapter,
    raw: dict[str, object],
) -> AnalysisService:
    adapter.accept_payload(raw)
    return AnalysisService(repository, registry)

@pytest.mark.parametrize("name", ["length", "template"])
def test_service_runs_analyzer_selected_by_name(
    analysis: AnalysisService, context: AnalysisContext, name: str
) -> None:
    report = analysis.run("sub-100", name, context)
    assert report.analyzer_id == name
    assert report.submission_id == "sub-100"

def test_service_rejects_report_of_a_broken_analyzer(
    analysis: AnalysisService, registry: AnalyzerRegistry, context: AnalysisContext
) -> None:
    registry.register("wrong_hash", WrongHashAnalyzer)
    with pytest.raises(AnalysisFailure):
        analysis.run("sub-100", "wrong_hash", context)

def test_new_analyzer_is_connected_without_changing_service(
    analysis: AnalysisService, registry: AnalyzerRegistry, context: AnalysisContext
) -> None:
    registry.register("note", NoteAnalyzer)
    assert analysis.run("sub-100", "note", context).analyzer_id == "note"