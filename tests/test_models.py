import pytest
from pydantic import ValidationError

from amcr_import_validation.models import (
    AGENT_OUTPUT_MODELS,
    Expected,
    HistoryEntry,
    StaticVerdict,
)


def _assert_strict(schema: dict, node: dict, path: str) -> None:
    if "$ref" in node:
        return
    if node.get("type") == "object" or "properties" in node:
        assert node.get("additionalProperties") is False, f"{path}: additionalProperties must be false"
        assert set(node.get("required", [])) == set(node.get("properties", {})), f"{path}: all properties required"
    for key, sub in node.get("properties", {}).items():
        _assert_strict(schema, sub, f"{path}.{key}")
    for key in ("items",):
        if isinstance(node.get(key), dict):
            _assert_strict(schema, node[key], f"{path}[]")
    for sub in node.get("anyOf", []):
        _assert_strict(schema, sub, f"{path}|")


@pytest.mark.parametrize("model", AGENT_OUTPUT_MODELS, ids=lambda m: m.__name__)
def test_model_json_schema_is_closed_object(model):
    schema = model.model_json_schema()
    assert schema["type"] == "object"
    _assert_strict(schema, schema, model.__name__)
    for name, sub in schema.get("$defs", {}).items():
        _assert_strict(schema, sub, name)


def test_models_reject_bad_enum():
    with pytest.raises(ValidationError):
        StaticVerdict(verdict="maybe", confidence=0.5, predicted_failure="", reasoning="", code_refs=[])


def test_models_reject_extra_fields():
    with pytest.raises(ValidationError):
        StaticVerdict(verdict="run", confidence=0.5, predicted_failure="", reasoning="", code_refs=[], extra=1)


def test_confidence_bounds():
    with pytest.raises(ValidationError):
        StaticVerdict(verdict="run", confidence=1.5, predicted_failure="", reasoning="", code_refs=[])


def test_expected_roundtrip():
    e = Expected.model_validate(
        {
            "performed_action": "update",
            "continue_on_error": False,
            "null_values": "",
            "batch_outcome": "accepted",
            "records": [
                {"file": "dokumenty", "ident": "C-DT-1", "outcome": "updated",
                 "fields": [{"name": "popis", "value": "x"}], "reason": ""}
            ],
            "side_effects": [],
        }
    )
    assert Expected.model_validate_json(e.model_dump_json()) == e


def test_history_entry_defaults():
    h = HistoryEntry(round=1, attack_id=None, title=None, stage="agent_error")
    assert h.outcome is None
