"""Exercise the installed Gemini SDK's real request serialization without network."""
import json

import httpx
import pytest
from google import genai
from google.genai import types
from pydantic import ValidationError

from video_factory import contracts
from video_factory.agents import _transport_schema

CONTRACTS = [value for value in vars(contracts).values()
             if isinstance(value, type) and issubclass(value, contracts.Contract)
             and value.__module__ == contracts.__name__
             # Metrics are provider data, never an LLM output. Their dynamic
             # missing_reasons map is not supported as a Developer API schema.
             and value is not contracts.MetricSnapshot]


@pytest.mark.parametrize("contract", CONTRACTS, ids=lambda value: value.__name__)
def test_contract_serializes_through_actual_gemini_sdk(contract):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {
            "role": "model", "parts": [{"text": "{}"}]}, "finishReason": "STOP"}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        client = genai.Client(api_key="offline-test-key", vertexai=False,
                              http_options=types.HttpOptions(httpx_client=transport))
        try:
            client.models.generate_content(model="gemini-3.5-flash-lite", contents="schema test",
                config=types.GenerateContentConfig(response_mime_type="application/json",
                                                    response_json_schema=contract.model_json_schema()))
        finally:
            client.close()

    assert len(requests) == 1
    config = requests[0]["generationConfig"]
    assert "responseSchema" not in config
    schema = config["responseJsonSchema"]
    assert schema == contract.model_json_schema()
    versions = []

    def inspect(node):
        if isinstance(node, dict):
            assert "additional_properties" not in node
            if "schema_version" in node.get("properties", {}):
                versions.append(node["properties"]["schema_version"])
                assert node["additionalProperties"] is False
            for value in node.values():
                inspect(value)
        elif isinstance(node, list):
            for value in node:
                inspect(value)

    inspect(schema)
    assert versions
    if contract in (contracts.Storyboard, contracts.QualityReport, contracts.ReferenceAnalysis):
        assert len(versions) > 1
    for version in versions:
        assert version["type"] == "integer"
        assert version["minimum"] == version["maximum"] == 1
        assert "const" not in version and "enum" not in version


@pytest.mark.parametrize("version", [0, 2, True, False, 1.0, "1", None])
def test_schema_version_rejects_every_value_except_integer_one(version):
    with pytest.raises(ValidationError):
        contracts.Contract.model_validate({"schema_version": version})


def test_version_wire_value_stays_integer_and_extra_fields_remain_forbidden():
    assert contracts.Contract().model_dump() == {"schema_version": 1}
    assert type(contracts.Contract.model_validate({"schema_version": 1}).schema_version) is int
    with pytest.raises(ValidationError):
        contracts.Contract.model_validate({"schema_version": 1, "unexpected": "field"})


def test_nested_invalid_schema_version_is_rejected():
    with pytest.raises(ValidationError):
        contracts.QualityReport.model_validate({"hook_clarity": 4, "punchline_clarity": 4,
            "visual_coherence": 4, "audiovisual_execution": 4, "technical_passed": True,
            "policy": {"schema_version": True, "allowed": True,
                       "unambiguous": True, "original": True}})


def test_compact_storyboard_schema_serializes_with_structure_and_property_names_intact():
    original = contracts.Storyboard.model_json_schema()
    unchanged = json.dumps(original, sort_keys=True)
    wire = _transport_schema(original)
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {
            "role": "model", "parts": [{"text": "{}"}]}, "finishReason": "STOP"}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        client = genai.Client(api_key="offline-test-key", vertexai=False,
                              http_options=types.HttpOptions(httpx_client=transport))
        try:
            client.models.generate_content(model="gemini-4-hydrogen", contents="schema test",
                config=types.GenerateContentConfig(response_mime_type="application/json",
                    response_json_schema=wire, max_output_tokens=8192))
        finally:
            client.close()
    config = requests[0]["generationConfig"]
    assert config["responseJsonSchema"] == wire
    assert config["maxOutputTokens"] == 8192
    assert json.dumps(original, sort_keys=True) == unchanged
    assert wire["required"] == original["required"]
    assert wire["additionalProperties"] is False
    brief = wire["$defs"]["CreativeBrief"]
    assert "title" in brief["properties"] and "title" in brief["required"]
    assert brief["properties"]["tone"]["enum"] == ["broad", "irreverent"]
    assert wire["properties"]["edit_shots"]["items"] == {"$ref": "#/$defs/EditShot"}
    shot = wire["$defs"]["EditShot"]
    assert shot["properties"]["caption_cues"]["items"] == {"$ref": "#/$defs/CaptionCue"}
    assert shot["properties"]["playback_rate"] == {"type": "number"}
    assert "maxItems" not in wire["properties"]["edit_shots"]
    assert "maxItems" not in shot["properties"]["caption_cues"]
    assert wire["$defs"]["CaptionCue"]["properties"]["end_seconds"] == {"type": "number"}
    assert original["properties"]["edit_shots"]["maxItems"] == 24


def test_wire_bound_removal_does_not_relax_local_timing_or_caption_validation():
    _transport_schema(contracts.Storyboard.model_json_schema())
    for rate in (0.1, 1.36, float("nan")):
        with pytest.raises(ValidationError):
            contracts.EditShot.model_validate({"source_scene_index": 0, "source_start_seconds": 0,
                "source_end_seconds": 3, "playback_rate": rate})
    with pytest.raises(ValidationError):
        contracts.CaptionCue(text="x" * 221, start_seconds=0, end_seconds=1)
    with pytest.raises(ValidationError):
        contracts.CaptionCue(text="Texto", start_seconds=1, end_seconds=1)
    with pytest.raises(ValidationError):
        contracts.EditShot.model_validate({"source_scene_index": 0, "source_start_seconds": 0,
            "source_end_seconds": 3, "unexpected": True})


def test_transport_schema_removes_bounds_recursively_but_preserves_named_properties():
    schema = {"title": "Outer", "type": "object", "properties": {
        "title": {"type": "string", "default": "", "minLength": 1, "maxLength": 5},
        "minimum": {"type": "number", "minimum": 0, "maximum": 5, "multipleOf": 0.1},
        "list": {"type": "array", "minItems": 1, "maxItems": 24, "items": {
            "type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}}}}
    result = _transport_schema(schema)
    assert result == {"type": "object", "properties": {
        "title": {"type": "string"}, "minimum": {"type": "number"},
        "list": {"type": "array", "items": {"type": "number"}}}}
