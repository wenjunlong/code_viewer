from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .artifacts import ArtifactStore
from .config import Settings
from .models import (
    Artifact,
    Evidence,
    FactObject,
    FactRelation,
    FactVersion,
    InputFact,
    Investigation,
    Publication,
    ReadDocument,
)


class InvestigationToolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ToolObservation:
    payload: dict[str, Any]
    item_count: int
    truncated: bool


class _ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _TargetArguments(_ToolArguments):
    target_id: int = Field(ge=1)


class _DefinitionArguments(_ToolArguments):
    stable_key: str = Field(min_length=1, max_length=1000)


class _SourceArguments(_ToolArguments):
    evidence_id: int = Field(ge=1)
    context_bytes: int = Field(default=20_000, ge=1000, le=200_000)


class _UsageArguments(_DefinitionArguments):
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=100)


class _QueryArguments(_ToolArguments):
    object_kind: str | None = Field(default=None, min_length=1, max_length=50)
    stable_key: str | None = Field(default=None, min_length=1, max_length=1000)
    relation_kind: str | None = Field(default=None, min_length=1, max_length=80)
    certainty: str | None = Field(default=None, pattern=r"^(declared|certain|possible|unknown)$")
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=100)


class _CompareArguments(_ToolArguments):
    base_sequence: int = Field(ge=1)
    head_sequence: int = Field(ge=1)
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=100)


_ARGUMENT_TYPES: dict[str, type[_ToolArguments]] = {
    "get_flow_context": _TargetArguments,
    "get_data_context": _TargetArguments,
    "get_object_definition": _DefinitionArguments,
    "read_source": _SourceArguments,
    "find_usage": _UsageArguments,
    "query_analysis": _QueryArguments,
    "compare_publications": _CompareArguments,
}


def tool_argument_json_schemas() -> list[dict[str, Any]]:
    """Return the distinct strict-schema candidates accepted by investigation tools."""
    schemas: list[dict[str, Any]] = []
    seen: set[type[_ToolArguments]] = set()
    for argument_type in _ARGUMENT_TYPES.values():
        if argument_type in seen:
            continue
        seen.add(argument_type)
        schemas.append(TypeAdapter(argument_type).json_schema())
    return schemas


def normalize_tool_arguments(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    argument_type = _ARGUMENT_TYPES.get(tool)
    if argument_type is None:
        raise InvestigationToolError("tool is not allowed")
    try:
        value = TypeAdapter(argument_type).validate_python(arguments)
    except ValidationError as exc:
        raise InvestigationToolError("tool arguments do not match the allowed schema") from exc
    return value.model_dump(mode="json", exclude_none=True)


def _integer(arguments: dict[str, Any], key: str, *, minimum: int = 1) -> int:
    value = arguments.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise InvestigationToolError(f"{key} must be an integer >= {minimum}")
    return value


def _string(arguments: dict[str, Any], key: str, *, max_length: int = 1000) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise InvestigationToolError(f"{key} must be a non-empty string")
    return value


def _cursor(value: Any) -> int:
    if value in (None, ""):
        return 0
    if not isinstance(value, str):
        raise InvestigationToolError("cursor must be a string")
    try:
        decoded = base64.urlsafe_b64decode(value.encode()).decode()
        offset = int(decoded)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvestigationToolError("cursor is invalid") from exc
    if offset < 0:
        raise InvestigationToolError("cursor is invalid")
    return offset


def _next_cursor(offset: int, count: int, limit: int) -> str | None:
    if count <= limit:
        return None
    return base64.urlsafe_b64encode(str(offset + limit).encode()).decode()


def _document(
    session: Session,
    investigation: Investigation,
    kind: str,
    identifier: int,
) -> dict[str, Any]:
    document = session.get(ReadDocument, (investigation.publication_id, kind, str(identifier)))
    if document is None or document.project_id != investigation.project_id:
        raise InvestigationToolError(f"{kind} target was not found in the fixed publication")
    return document.payload


def _evidence_payload(
    session: Session,
    settings: Settings,
    investigation: Investigation,
    evidence_id: int,
    context_bytes: int,
) -> dict[str, Any]:
    evidence = session.get(Evidence, evidence_id)
    if evidence is None or evidence.input_id != investigation.input_id:
        raise InvestigationToolError("evidence was not found in the fixed analysis input")
    content = ""
    truncated = False
    if evidence.artifact_id is not None:
        artifact = session.get(Artifact, evidence.artifact_id)
        if artifact is None or artifact.project_id != investigation.project_id:
            raise InvestigationToolError("evidence artifact does not belong to the project")
        raw = ArtifactStore(settings.artifact_root).read(artifact)
        locator = evidence.locator or {}
        start = locator.get("start_byte")
        end = locator.get("end_byte")
        if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= len(raw):
            raw = raw[start:end]
        truncated = len(raw) > context_bytes
        content = raw[:context_bytes].decode("utf-8", errors="replace")
    return {
        "id": evidence.id,
        "evidence_id": evidence.id,
        "kind": evidence.evidence_kind,
        "locator": evidence.locator,
        "content": content,
        "truncated": truncated,
    }


def _fact_item(session: Session, input_id: int, fact: FactObject) -> dict[str, Any]:
    mapping = session.get(InputFact, (input_id, fact.id))
    if mapping is None:
        raise InvestigationToolError("fact is not part of the fixed analysis input")
    version = session.get(FactVersion, mapping.fact_version_id)
    if version is None:
        raise InvestigationToolError("fact version is unavailable")
    return {
        "id": fact.id,
        "object_kind": fact.object_kind,
        "stable_key": fact.stable_key,
        "name": version.name,
        "qualified_name": version.qualified_name,
        "attributes": version.attributes,
        "evidence_id": version.primary_evidence_id,
    }


def _relation_item(relation: FactRelation) -> dict[str, Any]:
    return {
        "relation_key": relation.relation_key,
        "relation_kind": relation.relation_kind,
        "from_object_id": relation.from_object_id,
        "to_object_id": relation.to_object_id,
        "unresolved_target": relation.unresolved_target,
        "certainty": relation.certainty,
        "attributes": relation.attributes,
        "evidence_id": relation.evidence_id,
    }


def _project(value: Any, *, list_limit: int, string_limit: int) -> Any:
    if isinstance(value, dict):
        return {
            key: _project(item, list_limit=list_limit, string_limit=string_limit)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _project(item, list_limit=list_limit, string_limit=string_limit)
            for item in value[:list_limit]
        ]
    if isinstance(value, str) and len(value) > string_limit:
        return value[:string_limit]
    return value


def _bounded(payload: dict[str, Any], max_bytes: int) -> ToolObservation:
    items = payload.get("items")
    item_count = len(items) if isinstance(items, list) else 1
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    if len(encoded) <= max_bytes:
        return ToolObservation(payload, item_count, bool(payload.get("truncated", False)))
    for list_limit, string_limit in ((20, 2000), (10, 1000), (5, 500), (2, 250), (1, 100)):
        clipped = _project(payload, list_limit=list_limit, string_limit=string_limit)
        clipped["truncated"] = True
        if len(json.dumps(clipped, ensure_ascii=False, sort_keys=True).encode()) <= max_bytes:
            return ToolObservation(clipped, item_count, True)
    fallback = {
        "tool": payload.get("tool"),
        "status": payload.get("status"),
        "items": [],
        "limitations": ["Observation exceeded the configured byte limit."],
        "truncated": True,
    }
    return ToolObservation(fallback, item_count, True)


def execute_investigation_tool(
    session: Session,
    settings: Settings,
    investigation: Investigation,
    tool: str,
    arguments: dict[str, Any],
) -> ToolObservation:
    arguments = normalize_tool_arguments(tool, arguments)
    if tool == "get_flow_context":
        payload = {
            "tool": tool,
            "status": "complete",
            "item": _document(session, investigation, "flow", _integer(arguments, "target_id")),
            "limitations": [],
        }
    elif tool == "get_data_context":
        payload = {
            "tool": tool,
            "status": "complete",
            "item": _document(
                session, investigation, "data_object", _integer(arguments, "target_id")
            ),
            "limitations": [],
        }
    elif tool == "get_object_definition":
        key = _string(arguments, "stable_key")
        fact = session.scalar(
            select(FactObject).where(
                FactObject.project_id == investigation.project_id, FactObject.stable_key == key
            )
        )
        if fact is None:
            raise InvestigationToolError("fact was not found in the project")
        payload = {
            "tool": tool,
            "status": "complete",
            "item": _fact_item(session, investigation.input_id, fact),
            "limitations": [],
        }
    elif tool == "read_source":
        requested = arguments.get("context_bytes", 20_000)
        if not isinstance(requested, int) or isinstance(requested, bool):
            raise InvestigationToolError("context_bytes must be an integer")
        context_bytes = min(max(requested, 1000), settings.investigation_observation_bytes)
        item = _evidence_payload(
            session, settings, investigation, _integer(arguments, "evidence_id"), context_bytes
        )
        payload = {
            "tool": tool,
            "status": "complete",
            "item": item,
            "limitations": [],
            "truncated": item["truncated"],
        }
    elif tool == "find_usage":
        key = _string(arguments, "stable_key")
        fact = session.scalar(
            select(FactObject).where(
                FactObject.project_id == investigation.project_id, FactObject.stable_key == key
            )
        )
        if fact is None or session.get(InputFact, (investigation.input_id, fact.id)) is None:
            raise InvestigationToolError("fact was not found in the fixed analysis input")
        offset = _cursor(arguments.get("cursor"))
        limit = min(max(int(arguments.get("limit", 50)), 1), 100)
        rows = list(
            session.scalars(
                select(FactRelation)
                .where(
                    FactRelation.input_id == investigation.input_id,
                    or_(
                        FactRelation.from_object_id == fact.id, FactRelation.to_object_id == fact.id
                    ),
                )
                .order_by(FactRelation.id)
                .offset(offset)
                .limit(limit + 1)
            )
        )
        payload = {
            "tool": tool,
            "status": "complete",
            "items": [_relation_item(item) for item in rows[:limit]],
            "next_cursor": _next_cursor(offset, len(rows), limit),
            "limitations": [],
        }
    elif tool == "query_analysis":
        offset = _cursor(arguments.get("cursor"))
        limit_value = arguments.get("limit", 50)
        if not isinstance(limit_value, int) or isinstance(limit_value, bool):
            raise InvestigationToolError("limit must be an integer")
        limit = min(max(limit_value, 1), 100)
        relation_kind = arguments.get("relation_kind")
        certainty = arguments.get("certainty")
        if relation_kind is not None or certainty is not None:
            statement = select(FactRelation).where(FactRelation.input_id == investigation.input_id)
            if relation_kind is not None:
                statement = statement.where(
                    FactRelation.relation_kind == _string(arguments, "relation_kind", max_length=80)
                )
            if certainty is not None:
                statement = statement.where(
                    FactRelation.certainty == _string(arguments, "certainty", max_length=20)
                )
            rows = list(
                session.scalars(statement.order_by(FactRelation.id).offset(offset).limit(limit + 1))
            )
            items = [_relation_item(item) for item in rows[:limit]]
        else:
            statement = (
                select(FactObject)
                .join(InputFact, InputFact.object_id == FactObject.id)
                .where(
                    InputFact.input_id == investigation.input_id,
                    FactObject.project_id == investigation.project_id,
                )
            )
            if arguments.get("object_kind") is not None:
                statement = statement.where(
                    FactObject.object_kind == _string(arguments, "object_kind", max_length=50)
                )
            if arguments.get("stable_key") is not None:
                statement = statement.where(
                    FactObject.stable_key == _string(arguments, "stable_key")
                )
            rows = list(
                session.scalars(statement.order_by(FactObject.id).offset(offset).limit(limit + 1))
            )
            items = [_fact_item(session, investigation.input_id, item) for item in rows[:limit]]
        payload = {
            "tool": tool,
            "status": "complete",
            "items": items,
            "next_cursor": _next_cursor(offset, len(rows), limit),
            "limitations": [],
        }
    elif tool == "compare_publications":
        base_sequence = _integer(arguments, "base_sequence")
        head_sequence = _integer(arguments, "head_sequence")
        offset = _cursor(arguments.get("cursor"))
        limit = int(arguments.get("limit", 50))
        publications = list(
            session.scalars(
                select(Publication).where(
                    Publication.project_id == investigation.project_id,
                    Publication.sequence.in_([base_sequence, head_sequence]),
                )
            )
        )
        by_sequence = {item.sequence: item for item in publications}
        if set(by_sequence) != {base_sequence, head_sequence}:
            raise InvestigationToolError("both publications must belong to the project")
        base_documents = {
            (item.document_kind, item.document_key): item
            for item in session.scalars(
                select(ReadDocument).where(
                    ReadDocument.publication_id == by_sequence[base_sequence].id
                )
            )
        }
        head_documents = {
            (item.document_kind, item.document_key): item
            for item in session.scalars(
                select(ReadDocument).where(
                    ReadDocument.publication_id == by_sequence[head_sequence].id
                )
            )
        }
        keys = sorted(set(base_documents) | set(head_documents))
        changes = []
        for key in keys:
            before = base_documents.get(key)
            after = head_documents.get(key)
            if before is not None and after is not None and before.checksum == after.checksum:
                continue
            changes.append(
                {
                    "document_kind": key[0],
                    "document_key": key[1],
                    "change_kind": "added"
                    if before is None
                    else "removed"
                    if after is None
                    else "changed",
                    "before_checksum": before.checksum if before else None,
                    "after_checksum": after.checksum if after else None,
                }
            )
        items = changes[offset : offset + limit]
        payload = {
            "tool": tool,
            "status": "complete",
            "items": items,
            "next_cursor": _next_cursor(offset, len(changes) - offset, limit),
            "limitations": [],
            "truncated": offset + limit < len(changes),
        }
    else:
        raise InvestigationToolError("tool is not allowed")
    return _bounded(payload, settings.investigation_observation_bytes)
