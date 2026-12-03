from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from .artifacts import ArtifactStore
from .database_capture import MetadataCapture
from .models import (
    DatabaseConnection,
    DbCapture,
    Evidence,
    FactObject,
    FactRelation,
    FactVersion,
    InputFact,
    Repository,
)
from .snapshots import read_tree_files
from .source_adapters import EvidenceRef, FlowDraft, localized_diagnostic
from .source_adapters import registry as source_adapter_registry


@dataclass(slots=True)
class AnalysisSummary:
    files: int = 0
    mapper_statements: int = 0
    limitations: list[str] = field(default_factory=list)
    source_items: list[dict[str, Any]] = field(default_factory=list)
    data_items: list[dict[str, Any]] = field(default_factory=list)
    flow_items: list[dict[str, Any]] = field(default_factory=list)


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _stable_component(value: str) -> str:
    return quote(value, safe="")


def _relation_key(kind: str, *parts: str) -> str:
    return f"{kind}:{canonical_hash(list(parts))}"


def _selected(path: str, include: list[str], exclude: list[str]) -> bool:
    def matches(pattern: str) -> bool:
        if pattern in {"*", "**", "**/*"}:
            return True
        return fnmatch.fnmatch(path, pattern) or PurePosixPath(path).match(pattern)

    return any(matches(pattern) for pattern in include) and not any(
        matches(pattern) for pattern in exclude
    )


def _fact(
    session: Session,
    *,
    project_id: int,
    input_id: int,
    stable_key: str,
    object_kind: str,
    name: str,
    qualified_name: str | None,
    attributes: dict[str, Any],
    evidence_id: int | None,
) -> FactObject:
    obj = session.scalar(
        select(FactObject).where(
            FactObject.project_id == project_id,
            FactObject.stable_key == stable_key,
        )
    )
    if obj is None:
        obj = FactObject(project_id=project_id, stable_key=stable_key, object_kind=object_kind)
        session.add(obj)
        session.flush()
    payload = {"name": name, "qualified_name": qualified_name, "attributes": attributes}
    content_hash = canonical_hash(payload)
    version = session.scalar(
        select(FactVersion).where(
            FactVersion.object_id == obj.id,
            FactVersion.content_hash == content_hash,
        )
    )
    if version is None:
        version = FactVersion(
            object_id=obj.id,
            content_hash=content_hash,
            name=name,
            qualified_name=qualified_name,
            attributes=attributes,
            primary_evidence_id=evidence_id,
        )
        session.add(version)
        session.flush()
    mapping = session.get(InputFact, (input_id, obj.id))
    if mapping is None:
        session.add(InputFact(input_id=input_id, object_id=obj.id, fact_version_id=version.id))
    else:
        mapping.fact_version_id = version.id
    return obj


def _evidence(
    session: Session,
    *,
    input_id: int,
    evidence_kind: str,
    artifact_id: int | None,
    locator: dict[str, Any],
    excerpt_sha256: str | None,
) -> Evidence:
    candidates = session.scalars(
        select(Evidence).where(
            Evidence.input_id == input_id,
            Evidence.evidence_kind == evidence_kind,
            Evidence.artifact_id == artifact_id,
            Evidence.excerpt_sha256 == excerpt_sha256,
        )
    )
    existing = next((item for item in candidates if item.locator == locator), None)
    if existing is not None:
        return existing
    evidence = Evidence(
        input_id=input_id,
        evidence_kind=evidence_kind,
        artifact_id=artifact_id,
        locator=locator,
        excerpt_sha256=excerpt_sha256,
    )
    session.add(evidence)
    session.flush()
    return evidence


def _draft_evidence(
    session: Session,
    *,
    input_id: int,
    repository: Repository,
    reference: EvidenceRef,
    artifacts: dict[str, tuple[int, str]],
    contents: dict[str, bytes],
) -> Evidence:
    artifact_id, artifact_sha256 = artifacts[reference.path]
    span = reference.span
    if span is None:
        locator = {
            "repository_id": repository.id,
            "path": reference.path,
            "precision": "file",
        }
        excerpt_sha256 = artifact_sha256
    else:
        locator = {
            "repository_id": repository.id,
            "path": reference.path,
            "start_line": span.start_line,
            "start_col": span.start_col,
            "end_line": span.end_line,
            "end_col": span.end_col,
            "start_byte": span.start_byte,
            "end_byte": span.end_byte,
            "precision": "exact",
        }
        excerpt_sha256 = hashlib.sha256(
            contents[reference.path][span.start_byte : span.end_byte]
        ).hexdigest()
    return _evidence(
        session,
        input_id=input_id,
        evidence_kind="source",
        artifact_id=artifact_id,
        locator=locator,
        excerpt_sha256=excerpt_sha256,
    )


def _flow_item(
    flow: FlowDraft,
    *,
    facts: dict[str, FactObject],
    evidence: dict[EvidenceRef, Evidence],
) -> dict[str, Any]:
    entry = facts[flow.entry_fact_key]

    def evidence_item(reference: EvidenceRef) -> dict[str, Any]:
        return {
            "id": evidence[reference].id,
            "kind": "source",
            "label": reference.label,
        }

    nodes: list[dict[str, Any]] = []
    for node in flow.nodes:
        stable_source = [
            {
                "path": reference.path,
                "label": reference.label,
                "span": (
                    {
                        "start_byte": reference.span.start_byte,
                        "end_byte": reference.span.end_byte,
                    }
                    if reference.span is not None
                    else None
                ),
            }
            for reference in node.evidence
        ]
        item = {
            "id": node.id,
            "stable_key": (
                "flow-step:"
                f"{canonical_hash([flow.entry_fact_key, node.kind, node.title, stable_source])}"
            ),
            "kind": node.kind,
            "title": node.title,
            "summary": node.summary,
            "order": node.order,
            "certainty": node.certainty,
            "inputs": node.inputs,
            "outputs": node.outputs,
            "evidence": [evidence_item(item) for item in node.evidence],
        }
        if node.sql_statement_key is not None:
            item["sql_statement_id"] = facts[node.sql_statement_key].id
        nodes.append(item)
    summary = {
        "id": entry.id,
        "title": flow.title,
        "summary": flow.summary,
        "entry_kind": flow.entry_kind,
        "understanding_status": flow.understanding_status,
    }
    return {
        **summary,
        "detail": {
            **summary,
            "purpose": flow.purpose,
            "completion_meaning": flow.completion_meaning,
            "nodes": nodes,
            "links": [
                {
                    "from": item.from_id,
                    "to": item.to_id,
                    "kind": item.kind,
                    "label": item.label,
                    "certainty": item.certainty,
                }
                for item in flow.links
            ],
            "evidence": [evidence_item(item) for item in flow.evidence],
        },
    }


def analyze_repository(
    session: Session,
    store: ArtifactStore,
    *,
    project_id: int,
    input_id: int,
    repository: Repository,
    tree_oid: str,
    snapshot_files: tuple[tuple[str, bytes], ...] | None = None,
) -> AnalysisSummary:
    summary = AnalysisSummary()
    registry = source_adapter_registry.builtin_registry()
    recognized_suffixes = registry.suffixes
    files = snapshot_files
    if files is None:
        files = tuple(read_tree_files(repository=Path(repository.local_path), tree_oid=tree_oid))
    selected_files = tuple(
        (path, content)
        for path, content in files
        if _selected(path, repository.include_globs, repository.exclude_globs)
        and PurePosixPath(path).suffix.lower() in recognized_suffixes
    )
    artifacts: dict[str, tuple[int, str]] = {}
    contents = dict(selected_files)
    facts: dict[str, FactObject] = {}
    evidence: dict[EvidenceRef, Evidence] = {}

    for path, content in selected_files:
        suffix = PurePosixPath(path).suffix.lower()
        artifact = store.put_bytes(
            session,
            project_id=project_id,
            artifact_kind="source",
            content=content,
            media_type="text/plain",
        )
        artifacts[path] = (artifact.id, artifact.sha256)
        file_evidence = _evidence(
            session,
            input_id=input_id,
            evidence_kind="source",
            artifact_id=artifact.id,
            locator={"repository_id": repository.id, "path": path, "precision": "file"},
            excerpt_sha256=artifact.sha256,
        )
        stable_key = f"repo:{_stable_component(repository.name)}:file:{path}"
        file_object = _fact(
            session,
            project_id=project_id,
            input_id=input_id,
            stable_key=stable_key,
            object_kind="source_file",
            name=PurePosixPath(path).name,
            qualified_name=path,
            attributes={
                "path": path,
                "suffix": suffix,
                "size_bytes": len(content),
                "repository_name": repository.name,
            },
            evidence_id=file_evidence.id,
        )
        facts[stable_key] = file_object
        summary.files += 1
        summary.source_items.append({"id": file_object.id, "path": path, "kind": "source_file"})

    results = []
    for adapter in registry.adapters:
        adapter_files = tuple(
            (path, content)
            for path, content in selected_files
            if PurePosixPath(path).suffix.lower() in adapter.suffixes
        )
        if adapter_files:
            results.append(adapter.analyze(repository_name=repository.name, files=adapter_files))

    references = dict.fromkeys(
        [item.evidence for result in results for item in [*result.facts, *result.relations]]
        + [
            item
            for result in results
            for flow in result.flows
            for item in [
                *flow.evidence,
                *(reference for node in flow.nodes for reference in node.evidence),
            ]
        ]
    )
    for reference in references:
        evidence[reference] = _draft_evidence(
            session,
            input_id=input_id,
            repository=repository,
            reference=reference,
            artifacts=artifacts,
            contents=contents,
        )

    for result in results:
        for draft in result.facts:
            facts[draft.stable_key] = _fact(
                session,
                project_id=project_id,
                input_id=input_id,
                stable_key=draft.stable_key,
                object_kind=draft.object_kind,
                name=draft.name,
                qualified_name=draft.qualified_name,
                attributes=draft.attributes,
                evidence_id=evidence[draft.evidence].id,
            )
        summary.mapper_statements += result.data_accesses
        for limitation in result.limitations:
            if limitation not in summary.limitations:
                summary.limitations.append(localized_diagnostic(limitation))

    known_relation_keys = set(
        session.scalars(select(FactRelation.relation_key).where(FactRelation.input_id == input_id))
    )
    for result in results:
        for draft in result.relations:
            if draft.relation_key in known_relation_keys:
                continue
            target = facts.get(draft.to_key) if draft.to_key is not None else None
            session.add(
                FactRelation(
                    input_id=input_id,
                    relation_key=draft.relation_key,
                    relation_kind=draft.relation_kind,
                    from_object_id=facts[draft.from_key].id,
                    to_object_id=target.id if target is not None else None,
                    unresolved_target=draft.unresolved_target,
                    certainty=draft.certainty,
                    attributes=draft.attributes,
                    evidence_id=evidence[draft.evidence].id,
                    content_hash=canonical_hash(draft.attributes),
                )
            )
            known_relation_keys.add(draft.relation_key)
        summary.flow_items.extend(
            _flow_item(flow, facts=facts, evidence=evidence) for flow in result.flows
        )

    if summary.mapper_statements and repository.database_connection_id is None:
        summary.limitations.append("在仓库数据源明确映射到数据库连接前，SQL 表引用保持未绑定状态。")
    return summary


def bind_repository_database_facts(
    session: Session,
    *,
    input_id: int,
    repositories: list[Repository],
    connections: list[DatabaseConnection],
    data_items: list[dict[str, Any]],
    flow_items: list[dict[str, Any]],
) -> list[str]:
    """Resolve SQL targets only through an explicit repository database binding."""
    session.flush()
    repository_by_name = {item.name: item for item in repositories}
    connection_by_id = {item.id: item for item in connections}
    connection_by_name = {item.name: item for item in connections}
    pages = {int(item["id"]): item["detail"] for item in data_items}
    flow_pages = {int(item["id"]): item["detail"] for item in flow_items}
    flow_summaries = {
        int(item["id"]): {key: value for key, value in item.items() if key != "detail"}
        for item in flow_items
    }
    versions = {
        fact.id: version
        for fact, version in session.execute(
            select(FactObject, FactVersion)
            .join(InputFact, InputFact.object_id == FactObject.id)
            .join(FactVersion, FactVersion.id == InputFact.fact_version_id)
            .where(InputFact.input_id == input_id)
        )
    }
    database_objects: dict[tuple[str, str], FactObject] = {}
    database_columns: dict[tuple[str, str], FactObject] = {}
    for fact_id, version in versions.items():
        fact = session.get(FactObject, fact_id)
        if fact is None:
            continue
        connection_name = version.attributes.get("database_connection_name")
        if not isinstance(connection_name, str) or connection_name not in connection_by_name:
            continue
        if not version.qualified_name:
            continue
        if fact.object_kind in {"db_table", "db_view", "db_materialized_view"}:
            database_objects[(connection_name, version.qualified_name)] = fact
        elif fact.object_kind == "db_column":
            database_columns[(connection_name, version.qualified_name)] = fact

    limitations: list[str] = []
    bound_by_statement: dict[int, list[tuple[FactRelation, FactObject, str]]] = {}
    relations = session.scalars(
        select(FactRelation).where(
            FactRelation.input_id == input_id,
            FactRelation.relation_kind == "sql_table_reference",
        )
    )
    for relation in relations:
        statement = session.get(FactObject, relation.from_object_id)
        if statement is None:
            continue
        statement_version = versions.get(statement.id)
        repository_name = (
            statement_version.attributes.get("repository_name")
            if statement_version is not None
            else None
        )
        repository = (
            repository_by_name.get(repository_name) if isinstance(repository_name, str) else None
        )
        if repository is None or repository.database_connection_id is None:
            continue
        connection = connection_by_id.get(repository.database_connection_id)
        if connection is None:
            limitations.append(f"仓库 {repository.name} 的数据库绑定无效。")
            continue
        target = relation.unresolved_target or str(
            (relation.attributes or {}).get("original_target") or ""
        )
        target_parts = target.split(".")
        candidates: list[FactObject] = []
        existing_target = (
            session.get(FactObject, relation.to_object_id)
            if relation.to_object_id is not None
            else None
        )
        if (
            existing_target is not None
            and existing_target.id in versions
            and (relation.attributes or {}).get("database_connection_name") == connection.name
        ):
            candidates.append(existing_target)
        elif len(target_parts) == 2:
            schema, table = target_parts
            if schema in connection.allowed_schemas:
                candidate = database_objects.get((connection.name, f"{schema}.{table}"))
                if candidate is not None:
                    candidates.append(candidate)
        elif len(target_parts) == 1 and target:
            for schema in connection.allowed_schemas:
                candidate = database_objects.get((connection.name, f"{schema}.{target}"))
                if candidate is not None:
                    candidates.append(candidate)
        if len(candidates) != 1:
            limitations.append(
                f"仓库 {repository.name} 中的 SQL 目标 {target or '<dynamic>'} 保持未解析，"
                "因为它未能唯一指向一个允许访问的数据库对象。"
            )
            continue
        target_object = candidates[0]
        relation.to_object_id = target_object.id
        relation.unresolved_target = None
        relation.attributes = {
            **(relation.attributes or {}),
            "database_connection_name": connection.name,
            "original_target": target,
        }
        relation.content_hash = canonical_hash(relation.attributes)
        bound_by_statement.setdefault(statement.id, []).append(
            (relation, target_object, connection.name)
        )
        page = pages.get(target_object.id)
        statement_version = versions.get(statement.id)
        if page is not None and statement_version is not None:
            flow_relations = list(
                session.scalars(
                    select(FactRelation).where(
                        FactRelation.input_id == input_id,
                        FactRelation.relation_kind == "flow_sql_statement",
                        FactRelation.to_object_id == statement.id,
                    )
                )
            )
            related_flow_ids = [item.from_object_id for item in flow_relations]
            usage_flow_ids = related_flow_ids or [None]
            for flow_id in usage_flow_ids:
                page["usages"].append(
                    {
                        "access_kind": relation.attributes.get("access_kind", "unknown"),
                        "fields": relation.attributes.get("columns", []),
                        "certainty": relation.certainty,
                        "flow_id": flow_id,
                        "step_id": statement.id,
                        "evidence": {
                            "id": relation.evidence_id,
                            "kind": "source",
                            "label": statement_version.qualified_name or statement_version.name,
                        },
                    }
                )
            for flow_id in related_flow_ids:
                flow_summary = flow_summaries.get(flow_id)
                if flow_summary is not None and not any(
                    item["id"] == flow_id for item in page["related_flows"]
                ):
                    page["related_flows"].append(flow_summary)
                flow_page = flow_pages.get(flow_id)
                if flow_page is not None:
                    for node in flow_page["nodes"]:
                        if node.get("sql_statement_id") == statement.id:
                            node["data_object_id"] = target_object.id
                            node["outputs"] = [versions[target_object.id].qualified_name]

    for statement_id, bindings in bound_by_statement.items():
        if len(bindings) != 1:
            continue
        table_relation, table_object, connection_name = bindings[0]
        table_version = versions[table_object.id]
        for position, raw_column in enumerate(table_relation.attributes.get("columns", [])):
            column_name = str(raw_column).rsplit(".", 1)[-1].strip('"')
            column = database_columns.get(
                (connection_name, f"{table_version.qualified_name}.{column_name}")
            )
            if column is None:
                continue
            attributes = {
                "dialect": "postgres",
                "access_kind": table_relation.attributes.get("access_kind", "unknown"),
                "table_stable_key": table_object.stable_key,
            }
            statement = session.get(FactObject, statement_id)
            if statement is None:
                continue
            relation_key = _relation_key(
                "sql_column", statement.stable_key, str(position), column.stable_key
            )
            existing = session.scalar(
                select(FactRelation).where(
                    FactRelation.input_id == input_id,
                    FactRelation.relation_key == relation_key,
                )
            )
            if existing is None:
                session.add(
                    FactRelation(
                        input_id=input_id,
                        relation_key=relation_key,
                        relation_kind="sql_column_reference",
                        from_object_id=statement_id,
                        to_object_id=column.id,
                        certainty=table_relation.certainty,
                        attributes=attributes,
                        evidence_id=table_relation.evidence_id,
                        content_hash=canonical_hash(attributes),
                    )
                )
    return list(dict.fromkeys(limitations))


def store_database_capture(
    session: Session,
    store: ArtifactStore,
    *,
    project_id: int,
    input_id: int,
    connection: DatabaseConnection,
    capture: MetadataCapture,
) -> AnalysisSummary:
    summary = AnalysisSummary(limitations=list(capture.limitations))
    raw = capture.raw_bytes()
    artifact = store.put_bytes(
        session,
        project_id=project_id,
        artifact_kind="database_capture",
        content=raw,
        media_type="application/json",
    )
    capture_row = session.scalar(
        select(DbCapture).where(
            DbCapture.input_id == input_id,
            DbCapture.connection_id == connection.id,
        )
    )
    if capture_row is None:
        capture_row = DbCapture(
            input_id=input_id,
            connection_id=connection.id,
            status=capture.status,
            database_version=capture.database_version,
            scope={"allowed_schemas": connection.allowed_schemas},
            completeness={"scopes": capture.scopes},
            raw_artifact_id=artifact.id,
            fingerprint=artifact.sha256,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        session.add(capture_row)
    table_objects: dict[str, FactObject] = {}
    evidence_by_name: dict[str, Evidence] = {}

    for item in capture.objects:
        qualified = str(item["qualified_name"])
        evidence = _evidence(
            session,
            input_id=input_id,
            evidence_kind="database_definition",
            artifact_id=artifact.id,
            locator={
                "connection_id": connection.id,
                "schema": item["schema"],
                "object": item["name"],
                "qualified_name": qualified,
            },
            excerpt_sha256=artifact.sha256,
        )
        evidence_by_name[qualified] = evidence
        object_attributes = dict(item)
        object_attributes["database_connection_name"] = connection.name
        definition = object_attributes.pop("definition", None)
        if definition is not None:
            object_attributes["definition_sha256"] = hashlib.sha256(
                str(definition).encode()
            ).hexdigest()
        obj = _fact(
            session,
            project_id=project_id,
            input_id=input_id,
            stable_key=(f"db:{_stable_component(connection.name)}:{item['kind']}:{qualified}"),
            object_kind=f"db_{item['kind']}",
            name=str(item["name"]),
            qualified_name=qualified,
            attributes=object_attributes,
            evidence_id=evidence.id,
        )
        table_objects[qualified] = obj
        columns: list[dict[str, Any]] = []
        for ordinal, column in enumerate(item.get("columns", []), start=1):
            column_name = str(column.get("name", f"column_{ordinal}"))
            column_attributes = dict(column)
            column_attributes["ordinal"] = ordinal
            column_attributes["database_connection_name"] = connection.name
            column_obj = _fact(
                session,
                project_id=project_id,
                input_id=input_id,
                stable_key=(
                    f"db:{_stable_component(connection.name)}:column:{qualified}.{column_name}"
                ),
                object_kind="db_column",
                name=column_name,
                qualified_name=f"{qualified}.{column_name}",
                attributes=column_attributes,
                evidence_id=evidence.id,
            )
            relation_attributes = {"ordinal": ordinal}
            relation_key = _relation_key("contains", obj.stable_key, column_obj.stable_key)
            if (
                session.scalar(
                    select(FactRelation).where(
                        FactRelation.input_id == input_id,
                        FactRelation.relation_key == relation_key,
                    )
                )
                is None
            ):
                session.add(
                    FactRelation(
                        input_id=input_id,
                        relation_key=relation_key,
                        relation_kind="contains",
                        from_object_id=obj.id,
                        to_object_id=column_obj.id,
                        certainty="declared",
                        attributes=relation_attributes,
                        evidence_id=evidence.id,
                        content_hash=canonical_hash(relation_attributes),
                    )
                )
            columns.append(
                {
                    "id": column_obj.id,
                    "name": column_name,
                    "ordinal": ordinal,
                    "native_type": str(column.get("type", "unknown")),
                    "nullable": bool(column.get("nullable", True)),
                    "default_expression": column.get("default"),
                    "generated_expression": (
                        (column.get("computed") or {}).get("sqltext")
                        if isinstance(column.get("computed"), dict)
                        else column.get("computed")
                    ),
                    "comment": column.get("comment"),
                    "meaning": None,
                    "definition_status": "known",
                }
            )

        constraint_groups = [
            ("primary_key", [item.get("primary_key")] if item.get("primary_key") else []),
            ("foreign_key", item.get("foreign_keys", [])),
            ("unique", item.get("unique_constraints", [])),
            ("check", item.get("check_constraints", [])),
        ]
        constraints: list[dict[str, Any]] = []
        for constraint_kind, definitions in constraint_groups:
            for position, definition in enumerate(definitions):
                definition = definition or {}
                constraint_name = str(definition.get("name") or f"{constraint_kind}_{position}")
                _fact(
                    session,
                    project_id=project_id,
                    input_id=input_id,
                    stable_key=(
                        f"db:{_stable_component(connection.name)}:constraint:{qualified}:"
                        f"{constraint_kind}:{constraint_name}"
                    ),
                    object_kind="db_constraint",
                    name=constraint_name,
                    qualified_name=f"{qualified}.{constraint_name}",
                    attributes={
                        "database_connection_name": connection.name,
                        "constraint_kind": constraint_kind,
                        **definition,
                    },
                    evidence_id=evidence.id,
                )
                target = None
                if constraint_kind == "foreign_key":
                    target_schema = definition.get("referred_schema") or item["schema"]
                    target_table = definition.get("referred_table")
                    if target_table:
                        target = f"{target_schema}.{target_table}"
                constraints.append(
                    {
                        "name": constraint_name,
                        "kind": constraint_kind,
                        "columns": definition.get("constrained_columns")
                        or definition.get("column_names", []),
                        "target": target,
                        "referred_columns": definition.get("referred_columns", []),
                        "onupdate": definition.get("onupdate"),
                        "ondelete": definition.get("ondelete"),
                        "expression": definition.get("sqltext"),
                        "status": "enabled",
                    }
                )
        indexes: list[dict[str, Any]] = []
        for position, definition in enumerate(item.get("indexes", [])):
            index_name = str(definition.get("name") or f"index_{position}")
            _fact(
                session,
                project_id=project_id,
                input_id=input_id,
                stable_key=(
                    f"db:{_stable_component(connection.name)}:index:{qualified}:{index_name}"
                ),
                object_kind="db_index",
                name=index_name,
                qualified_name=f"{qualified}.{index_name}",
                attributes={
                    "database_connection_name": connection.name,
                    **definition,
                },
                evidence_id=evidence.id,
            )
            dialect_options = definition.get("dialect_options") or {}
            indexes.append(
                {
                    "name": index_name,
                    "unique": bool(definition.get("unique", False)),
                    "method": dialect_options.get("postgresql_using"),
                    "parts": definition.get("column_names", []),
                    "predicate": dialect_options.get("postgresql_where"),
                }
            )
        page = {
            "id": obj.id,
            "kind": item["kind"],
            "qualified_name": qualified,
            "summary": None,
            "definition_status": item.get("definition_status", "partial"),
            "understanding_status": "missing",
            "purpose": None,
            "columns": columns,
            "constraints": constraints,
            "indexes": indexes,
            "usages": [],
            "related_flows": [],
            "evidence": [{"id": evidence.id, "kind": "database_definition", "label": qualified}],
        }
        summary.data_items.append(
            {
                "id": obj.id,
                "kind": item["kind"],
                "qualified_name": qualified,
                "summary": None,
                "definition_status": item.get("definition_status", "partial"),
                "understanding_status": "missing",
                "detail": page,
            }
        )

    for item in capture.objects:
        source = table_objects[str(item["qualified_name"])]
        evidence = evidence_by_name[str(item["qualified_name"])]
        for position, foreign_key in enumerate(item.get("foreign_keys", [])):
            target_schema = foreign_key.get("referred_schema") or item["schema"]
            target_name = foreign_key.get("referred_table")
            if not target_name:
                continue
            target_qualified = f"{target_schema}.{target_name}"
            target = table_objects.get(target_qualified)
            attributes = {
                "name": foreign_key.get("name"),
                "constrained_columns": foreign_key.get("constrained_columns", []),
                "referred_columns": foreign_key.get("referred_columns", []),
            }
            relation_key = _relation_key(
                "foreign_key",
                source.stable_key,
                str(foreign_key.get("name") or position),
            )
            if (
                session.scalar(
                    select(FactRelation).where(
                        FactRelation.input_id == input_id,
                        FactRelation.relation_key == relation_key,
                    )
                )
                is None
            ):
                session.add(
                    FactRelation(
                        input_id=input_id,
                        relation_key=relation_key,
                        relation_kind="database_foreign_key",
                        from_object_id=source.id,
                        to_object_id=target.id if target else None,
                        unresolved_target=None if target else target_qualified,
                        certainty="declared",
                        attributes=attributes,
                        evidence_id=evidence.id,
                        content_hash=canonical_hash(attributes),
                    )
                )
    return summary
