from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from a_system.main import app

ROOT = Path(__file__).resolve().parents[1]
METHODS = {"get", "post", "put", "patch", "delete"}
MIDDLEWARE_PARAMETERS = {("header", "X-CSRF-Token")}
RUNTIME_ONLY_PARAMETERS = {("header", "X-Dev-Role")}


def _resolve(value: Any, spec: dict[str, Any]) -> Any:
    seen: set[str] = set()
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise AssertionError(f"unsupported OpenAPI reference: {reference!r}")
        if reference in seen:
            raise AssertionError(f"cyclic OpenAPI reference: {reference}")
        seen.add(reference)
        resolved: Any = spec
        try:
            for part in reference[2:].split("/"):
                resolved = resolved[part]
        except (KeyError, TypeError) as exc:
            raise AssertionError(f"unresolved OpenAPI reference: {reference}") from exc
        value = resolved
    return value


def _validate_references(value: Any, spec: dict[str, Any]) -> None:
    if isinstance(value, dict):
        if "$ref" in value:
            _resolve(value, spec)
        for item in value.values():
            _validate_references(item, spec)
    elif isinstance(value, list):
        for item in value:
            _validate_references(item, spec)


def _flatten_schema(value: Any, spec: dict[str, Any]) -> dict[str, Any]:
    value = _resolve(value or {}, spec)
    if not isinstance(value, dict):
        return {}
    result = {key: item for key, item in value.items() if key != "allOf"}
    properties = dict(result.get("properties", {}))
    required = set(result.get("required", []))
    for part in value.get("allOf", []):
        flattened = _flatten_schema(part, spec)
        properties.update(flattened.get("properties", {}))
        required.update(flattened.get("required", []))
        for key, item in flattened.items():
            if key not in {"properties", "required"} and key not in result:
                result[key] = item
    if properties:
        result["properties"] = properties
    if required:
        result["required"] = sorted(required)
    return result


def _base_type(value: Any, spec: dict[str, Any]) -> tuple[str, ...]:
    schema = _flatten_schema(value, spec)
    alternatives = schema.get("oneOf") or schema.get("anyOf")
    if isinstance(alternatives, list):
        types = {
            item_type
            for item in alternatives
            for item_type in _base_type(item, spec)
        }
        return tuple(sorted(types))
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        return tuple(sorted(str(item) for item in raw_type))
    return (str(raw_type),) if raw_type is not None else ()


def _field_signature(value: Any, spec: dict[str, Any]) -> dict[str, Any]:
    schema = _flatten_schema(value, spec)
    signature: dict[str, Any] = {"type": _base_type(schema, spec)}
    sources = [schema]
    alternatives = schema.get("oneOf") or schema.get("anyOf")
    if isinstance(alternatives, list):
        sources.extend(_flatten_schema(item, spec) for item in alternatives)
    for key in (
        "enum",
        "const",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "default",
    ):
        for source in sources:
            if key in source and not (key == "default" and source[key] is None):
                signature[key] = source[key]
                break
    return signature


def _operation_map(spec: dict[str, Any], *, runtime: bool) -> dict[tuple[str, str], dict[str, Any]]:
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for raw_path, path_item in spec["paths"].items():
        path = raw_path.removeprefix("/api/v1") if runtime else raw_path
        for method, operation in path_item.items():
            if method.lower() in METHODS:
                result[(method.upper(), path)] = operation
    return result


def _parameters(
    spec: dict[str, Any], path: str, operation: dict[str, Any], *, runtime: bool
) -> dict[tuple[str, str], dict[str, Any]]:
    raw_path = f"/api/v1{path}" if runtime else path
    path_item = spec["paths"][raw_path]
    values = [*path_item.get("parameters", []), *operation.get("parameters", [])]
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for value in values:
        parameter = _resolve(value, spec)
        result[(parameter["in"], parameter["name"])] = parameter
    return result


def _json_schema(container: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    media = container.get("content", {}).get("application/json")
    if not isinstance(media, dict) or "schema" not in media:
        raise AssertionError("application/json schema is missing")
    return _flatten_schema(media["schema"], spec)


def _assert_request_schema(
    operation_id: str,
    expected_operation: dict[str, Any],
    actual_operation: dict[str, Any],
    contract: dict[str, Any],
    runtime: dict[str, Any],
) -> None:
    expected_body = expected_operation.get("requestBody")
    actual_body = actual_operation.get("requestBody")
    if bool(expected_body) != bool(actual_body):
        raise AssertionError(f"{operation_id}: request body presence differs")
    if expected_body is None:
        return
    if bool(expected_body.get("required")) != bool(actual_body.get("required")):
        raise AssertionError(f"{operation_id}: request body required flag differs")
    expected = _json_schema(expected_body, contract)
    actual = _json_schema(actual_body, runtime)
    for keyword in ("additionalProperties", "minProperties"):
        if expected.get(keyword) != actual.get(keyword):
            raise AssertionError(
                f"{operation_id}: request {keyword} differs: "
                f"expected={expected.get(keyword)!r}, actual={actual.get(keyword)!r}"
            )
    if set(expected.get("properties", {})) != set(actual.get("properties", {})):
        raise AssertionError(f"{operation_id}: request fields differ")
    if set(expected.get("required", [])) != set(actual.get("required", [])):
        raise AssertionError(f"{operation_id}: required request fields differ")
    for name, expected_field in expected.get("properties", {}).items():
        expected_signature = _field_signature(expected_field, contract)
        actual_signature = _field_signature(actual["properties"][name], runtime)
        if expected_signature != actual_signature:
            raise AssertionError(
                f"{operation_id}: request field {name!r} differs: "
                f"expected={expected_signature!r}, actual={actual_signature!r}"
            )


def _assert_response_schema(
    operation_id: str,
    expected_operation: dict[str, Any],
    actual_operation: dict[str, Any],
    contract: dict[str, Any],
    runtime: dict[str, Any],
) -> None:
    expected_success = sorted(
        status for status in expected_operation["responses"] if str(status).startswith("2")
    )
    actual_success = sorted(
        status for status in actual_operation["responses"] if str(status).startswith("2")
    )
    if expected_success != actual_success or len(expected_success) != 1:
        raise AssertionError(
            f"{operation_id}: success statuses differ: {expected_success!r} != {actual_success!r}"
        )
    expected = _json_schema(expected_operation["responses"][expected_success[0]], contract)
    actual = _json_schema(actual_operation["responses"][actual_success[0]], runtime)
    if set(expected.get("properties", {})) != set(actual.get("properties", {})):
        raise AssertionError(f"{operation_id}: response fields differ")
    if set(expected.get("required", [])) != set(actual.get("required", [])):
        raise AssertionError(f"{operation_id}: required response fields differ")
    for name, expected_field in expected.get("properties", {}).items():
        expected_type = _base_type(expected_field, contract)
        actual_type = _base_type(actual["properties"][name], runtime)
        if expected_type != actual_type:
            raise AssertionError(
                f"{operation_id}: response field {name!r} type differs: "
                f"{expected_type!r} != {actual_type!r}"
            )


def _problem_schema(container: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    response = _resolve(container, spec)
    media = response.get("content", {}).get("application/problem+json")
    if not isinstance(media, dict) or "schema" not in media:
        raise AssertionError("application/problem+json schema is missing")
    return _flatten_schema(media["schema"], spec)


def _assert_error_responses(
    operation_id: str,
    expected_operation: dict[str, Any],
    actual_operation: dict[str, Any],
    contract: dict[str, Any],
    runtime: dict[str, Any],
) -> None:
    expected_responses = expected_operation["responses"]
    actual_responses = actual_operation["responses"]
    if "default" in expected_responses:
        _problem_schema(expected_responses["default"], contract)
    expected_statuses = {
        str(status)
        for status in expected_responses
        if str(status) != "default" and not str(status).startswith("2")
    }
    actual_statuses = {str(status) for status in actual_responses}
    missing = expected_statuses - actual_statuses
    if missing:
        raise AssertionError(
            f"{operation_id}: documented error statuses are absent at runtime: {sorted(missing)!r}"
        )
    for status in sorted(expected_statuses):
        expected = _problem_schema(expected_responses[status], contract)
        actual = _problem_schema(actual_responses[status], runtime)
        if set(expected.get("properties", {})) != set(actual.get("properties", {})):
            raise AssertionError(f"{operation_id}: {status} problem fields differ")
        if set(expected.get("required", [])) != set(actual.get("required", [])):
            raise AssertionError(f"{operation_id}: {status} problem required fields differ")
        for name, expected_field in expected.get("properties", {}).items():
            if _base_type(expected_field, contract) != _base_type(
                actual["properties"][name], runtime
            ):
                raise AssertionError(
                    f"{operation_id}: {status} problem field {name!r} type differs"
                )


def main() -> None:
    contract = yaml.safe_load((ROOT / "docs" / "A系统_V1_OpenAPI.yaml").read_text())
    runtime = app.openapi()
    _validate_references(contract, contract)
    expected = _operation_map(contract, runtime=False)
    actual = _operation_map(runtime, runtime=True)
    if set(expected) != set(actual):
        raise SystemExit(
            f"OpenAPI operation mismatch: missing={sorted(set(expected) - set(actual))!r}, "
            f"extra={sorted(set(actual) - set(expected))!r}"
        )
    for (method, path), expected_operation in expected.items():
        actual_operation = actual[(method, path)]
        operation_id = expected_operation["operationId"]
        if operation_id != actual_operation.get("operationId"):
            raise AssertionError(f"{method} {path}: operationId differs")
        expected_parameters = _parameters(contract, path, expected_operation, runtime=False)
        actual_parameters = _parameters(runtime, path, actual_operation, runtime=True)
        expected_keys = set(expected_parameters) - MIDDLEWARE_PARAMETERS
        actual_keys = set(actual_parameters) - RUNTIME_ONLY_PARAMETERS
        if expected_keys != actual_keys:
            raise AssertionError(
                f"{operation_id}: parameters differ: "
                f"missing={sorted(expected_keys - actual_keys)!r}, "
                f"extra={sorted(actual_keys - expected_keys)!r}"
            )
        for key in expected_keys:
            if key != ("header", "If-Match") and bool(
                expected_parameters[key].get("required")
            ) != bool(actual_parameters[key].get("required")):
                raise AssertionError(f"{operation_id}: parameter {key!r} required flag differs")
        _assert_request_schema(
            operation_id, expected_operation, actual_operation, contract, runtime
        )
        _assert_response_schema(
            operation_id, expected_operation, actual_operation, contract, runtime
        )
        _assert_error_responses(
            operation_id, expected_operation, actual_operation, contract, runtime
        )
    print(f"openapi_ok operations={len(actual)} version={app.version} schemas=validated")


if __name__ == "__main__":
    main()
