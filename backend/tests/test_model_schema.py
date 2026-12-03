from __future__ import annotations

import json
from typing import Any

import httpx

from a_system.config import Settings
from a_system.investigation_agent import (
    AgentAction,
    OpenAICompatibleInvestigationClient,
    investigation_decision_schema,
)
from a_system.model_client import ExplanationResult, strict_response_schema


def _assert_strict_objects(value: Any) -> None:
    if isinstance(value, dict):
        assert "default" not in value
        properties = value.get("properties")
        if isinstance(properties, dict):
            assert value.get("required") == list(properties)
        for child in value.values():
            _assert_strict_objects(child)
    elif isinstance(value, list):
        for child in value:
            _assert_strict_objects(child)


def test_model_response_schemas_require_every_declared_property() -> None:
    explanation = strict_response_schema(ExplanationResult.model_json_schema())
    investigation = investigation_decision_schema()

    _assert_strict_objects(explanation)
    _assert_strict_objects(investigation)

    assert investigation["type"] == "object"
    assert investigation["required"] == ["decision"]
    assert "anyOf" in investigation["properties"]["decision"]
    arguments = investigation["$defs"]["AgentAction"]["properties"]["arguments"]
    assert "additionalProperties" not in arguments
    assert len(arguments["anyOf"]) == 6
    assert all(candidate["additionalProperties"] is False for candidate in arguments["anyOf"])


def test_investigation_client_uses_and_parses_decision_envelope(tmp_path) -> None:  # type: ignore[no-untyped-def]
    secret = tmp_path / "model-key"
    secret.write_text("test-key\n", encoding="utf-8")
    settings = Settings(
        model_base_url="https://model.invalid/v1",
        model_name="fixed-model",
        model_api_key_file=secret,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        request_body = json.loads(request.content)
        schema = request_body["response_format"]["json_schema"]["schema"]
        assert schema["type"] == "object"
        assert schema["required"] == ["decision"]
        content = {
            "decision": {
                "type": "action",
                "rationale_summary": "Read the fixed flow context.",
                "tool": "get_flow_context",
                "arguments": {"target_id": 7},
            }
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = OpenAICompatibleInvestigationClient(settings)
    client.client.close()
    client.client = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url=settings.model_base_url,
    )
    try:
        response = client.decide({"remaining_seconds": 30})
    finally:
        client.close()

    assert isinstance(response.decision, AgentAction)
    assert response.decision.tool == "get_flow_context"
    assert response.decision.arguments == {"target_id": 7}


def test_investigation_client_repairs_invalid_structured_output(tmp_path) -> None:  # type: ignore[no-untyped-def]
    secret = tmp_path / "model-key"
    secret.write_text("test-key\n", encoding="utf-8")
    settings = Settings(
        model_base_url="https://model.invalid/v1",
        model_name="fixed-model",
        model_api_key_file=secret,
    )
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            content = {"decision": {"type": "final", "result": {}}}
        else:
            content = {
                "decision": {
                    "type": "action",
                    "rationale_summary": "Read the fixed flow context.",
                    "tool": "get_flow_context",
                    "arguments": {"target_id": 7},
                }
            }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = OpenAICompatibleInvestigationClient(settings)
    client.client.close()
    client.client = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url=settings.model_base_url,
    )
    try:
        response = client.decide({"remaining_seconds": 30})
    finally:
        client.close()

    assert len(requests) == 2
    assert requests[1]["messages"][-1]["role"] == "user"
    assert "schema validation" in requests[1]["messages"][-1]["content"]
    assert isinstance(response.decision, AgentAction)
    assert response.usage.input_tokens == 20
    assert response.usage.output_tokens == 10
