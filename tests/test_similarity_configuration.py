import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from school_lab.errors import ErrorCode, SubmissionError
from school_lab.similarity.configuration import (
    AnalyzerConfig, AssignmentCatalog, load_assignments, load_config,
)

DATA = Path(__file__).parent.parent / "data"

@pytest.fixture
def config_raw() -> dict[str, object]:
    return json.loads((DATA / "lab2_config.json").read_text(encoding="utf-8"))

@pytest.fixture
def catalog_raw() -> dict[str, object]:
    return json.loads((DATA / "lab2_assignments.json").read_text(encoding="utf-8"))

def test_prepared_files_are_loaded() -> None:
    config = load_config(DATA / "lab2_config.json")
    catalog = load_assignments(DATA / "lab2_assignments.json")
    assert config.shingle_size == 3 and config.top_k == 3
    assert config.evidence_limit == 3
    template = catalog.get_template("squares", "iterable", "1")
    assert template is not None
    assert template.source == "from typing import Iterable\n"
    assert template.origin
    assert catalog.get_assignment("other-task").assignment_id == "other-task"

@pytest.mark.parametrize("field,value", [
    ("method", "ast"), ("implementation_version", "2"), ("shingle_size", 0),
    ("shingle_size", True), ("top_k", "3"), ("top_k", -1),
    ("drop_comments", False), ("drop_comments", 1), ("drop_service_tokens", False),
    ("normalize_names", True), ("template_policy", "fuzzy"),
    ("syntax_error_policy", "ignore"), ("empty_union_score", 1),
    ("same_assignment_only", False), ("exclude_same_student", False),
    ("evidence_limit", -1), ("unknown", "extra"),
])
def test_unsupported_or_invalid_settings_are_rejected(
    config_raw: dict[str, object], field: str, value: object,
) -> None:
    config_raw[field] = value
    with pytest.raises(ValidationError):
        AnalyzerConfig.model_validate(config_raw)

@pytest.mark.parametrize("field", ["method", "shingle_size", "top_k"])
def test_missing_settings_are_rejected(config_raw: dict[str, object], field: str) -> None:
    del config_raw[field]
    with pytest.raises(ValidationError):
        AnalyzerConfig.model_validate(config_raw)

@pytest.mark.parametrize("version", [2, True, "1"])
def test_catalog_version_is_checked(catalog_raw: dict[str, object], version: object) -> None:
    catalog_raw["schema_version"] = version
    with pytest.raises(ValidationError):
        AssignmentCatalog.model_validate(catalog_raw)

def test_repeated_assignment_is_rejected(catalog_raw: dict[str, object]) -> None:
    catalog_raw["assignments"].append(copy.deepcopy(catalog_raw["assignments"][0]))
    with pytest.raises(ValidationError, match="assignment_id"):
        AssignmentCatalog.model_validate(catalog_raw)

def test_repeated_template_version_is_rejected(catalog_raw: dict[str, object]) -> None:
    templates = catalog_raw["assignments"][0]["templates"]
    templates.append(copy.deepcopy(templates[0]))
    with pytest.raises(ValidationError, match="версии шаблона"):
        AssignmentCatalog.model_validate(catalog_raw)

def test_template_lookup_uses_assignment_and_version(catalog_raw: dict[str, object]) -> None:
    first, second = catalog_raw["assignments"]
    changed = {**first["templates"][0], "version": "2", "source": "import math\n"}
    first["templates"].append(changed)
    second["templates"][0]["source"] = "import sys\n"
    catalog = AssignmentCatalog.model_validate(catalog_raw)
    assert catalog.get_template("squares", "iterable", "2").source == "import math\n"
    assert catalog.get_template("other-task", "iterable", "1").source == "import sys\n"
    assert catalog.get_template("squares", "iterable", "1").source == "from typing import Iterable\n"

@pytest.mark.parametrize("assignment,identifier,version", [
    ("missing", None, None), ("squares", "missing", "1"),
    ("squares", "iterable", "missing"), ("squares", "iterable", None),
    ("squares", None, "1"),
])
def test_invalid_template_reference_is_reported(assignment: str, identifier: str | None, version: str | None) -> None:
    catalog = load_assignments(DATA / "lab2_assignments.json")
    with pytest.raises(SubmissionError) as error:
        catalog.get_template(assignment, identifier, version)
    assert error.value.code == ErrorCode.SCHEMA_ERROR

def test_submission_can_have_no_template() -> None:
    catalog = load_assignments(DATA / "lab2_assignments.json")
    assert catalog.get_template("squares", None, None) is None

@pytest.mark.parametrize("loader", [load_config, load_assignments])
@pytest.mark.parametrize("text", ['{"key": 1, "key": 2}', '{"value": NaN}', '{broken'])
def test_loaders_reject_invalid_json(tmp_path: Path, loader, text: str) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SubmissionError) as error:
        loader(path)
    assert error.value.code == ErrorCode.INVALID_JSON

def test_template_requires_matching_policy_and_origin(catalog_raw: dict[str, object]) -> None:
    template = catalog_raw["assignments"][0]["templates"][0]
    template["matching"] = "fuzzy"
    del template["origin"]
    with pytest.raises(ValidationError):
        AssignmentCatalog.model_validate(catalog_raw)