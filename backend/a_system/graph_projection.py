from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .presentation import ranked_overview_items


def _stable_id(prefix: str, *parts: object) -> str:
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{prefix}:{hashlib.sha256(raw).hexdigest()[:20]}"


def _evidence_ids(value: object) -> list[int]:
    if not isinstance(value, list):
        return []
    return sorted(
        {
            int(item["id"])
            for item in value
            if isinstance(item, dict) and isinstance(item.get("id"), int)
        }
    )


def _certainty(value: object) -> str:
    normalized = str(value or "unknown").lower()
    if normalized in {"declared", "certain", "possible", "unknown"}:
        return normalized
    if normalized == "exact":
        return "certain"
    return "possible"


def _unique_id(
    prefix: str,
    parts: tuple[object, ...],
    occurrences: dict[str, int],
) -> str:
    base = _stable_id(prefix, *parts)
    occurrence = occurrences.get(base, 0)
    occurrences[base] = occurrence + 1
    return base if occurrence == 0 else f"{base}:{occurrence + 1}"


def _coverage(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    complete: bool,
    unresolved: int = 0,
    total_nodes: int | None = None,
    total_edges: int | None = None,
    truncation_reason: str | None = None,
) -> dict[str, Any]:
    return {
        "complete": complete,
        "included_node_count": len(nodes),
        "total_node_count": total_nodes if total_nodes is not None else len(nodes),
        "included_edge_count": len(edges),
        "total_edge_count": total_edges if total_edges is not None else len(edges),
        "truncated": truncation_reason is not None,
        "truncation_reason": truncation_reason,
        "unresolved_edge_count": unresolved,
    }


def _index_item(graph: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": graph["id"],
        "graph_kind": graph["graph_kind"],
        "title": graph["title"],
        "subject_kind": graph["subject_kind"],
        "subject_id": graph["subject_id"],
        "node_count": len(graph["nodes"]),
        "edge_count": len(graph["edges"]),
        "complete": graph["coverage"]["complete"],
    }


def _flow_node(flow_id: int, item: dict[str, Any]) -> dict[str, Any]:
    stable_key = str(
        item.get("stable_key")
        or _stable_id(
            f"flow:{flow_id}:step",
            item.get("kind"),
            item.get("title"),
            _evidence_ids(item.get("evidence")),
        )
    )
    node_id = _stable_id("node", stable_key)
    return {
        "id": node_id,
        "stable_key": stable_key,
        "kind": str(item.get("kind") or "step"),
        "title": str(item.get("title") or f"步骤 {item['id']}"),
        "summary": item.get("summary"),
        "reference_kind": "flow",
        "reference_id": flow_id,
        "certainty": _certainty(item.get("certainty")),
        "evidence_ids": _evidence_ids(item.get("evidence")),
        "status": "resolved",
        "group_id": f"flow:{flow_id}",
        "attributes": {
            key: item[key]
            for key in ("data_object_id", "sql_statement_id", "inputs", "outputs", "order")
            if key in item
        },
    }


def build_control_flow_graph(flow_item: dict[str, Any]) -> dict[str, Any]:
    flow_id = int(flow_item["id"])
    detail = flow_item.get("detail") if isinstance(flow_item.get("detail"), dict) else flow_item
    raw_nodes = detail.get("nodes", []) if isinstance(detail, dict) else []
    raw_edges = detail.get("links", []) if isinstance(detail, dict) else []
    nodes = [_flow_node(flow_id, item) for item in raw_nodes if isinstance(item, dict)]
    node_ids = {node["id"] for node in nodes}
    node_id_by_local_id = {
        item["id"]: node["id"]
        for item, node in zip(
            (item for item in raw_nodes if isinstance(item, dict)),
            nodes,
            strict=True,
        )
    }
    evidence_by_node = {node["id"]: node["evidence_ids"] for node in nodes}
    edges: list[dict[str, Any]] = []
    edge_occurrences: dict[str, int] = {}
    for position, item in enumerate(raw_edges):
        if not isinstance(item, dict):
            continue
        source = node_id_by_local_id.get(item.get("from"), f"missing:{item.get('from')}")
        target = node_id_by_local_id.get(item.get("to"), f"missing:{item.get('to')}")
        edge_evidence = sorted(
            set(evidence_by_node.get(source, [])) | set(evidence_by_node.get(target, []))
        )
        edges.append(
            {
                "id": _unique_id(
                    f"flow:{flow_id}:edge",
                    (source, target, item.get("kind"), item.get("label")),
                    edge_occurrences,
                ),
                "source": source,
                "target": target,
                "kind": str(item.get("kind") or "next"),
                "label": item.get("label"),
                "certainty": _certainty(item.get("certainty")),
                "evidence_ids": edge_evidence,
                "direction": "forward",
                "attributes": {"order": position},
            }
        )
    incoming = {edge["target"] for edge in edges if edge["target"] in node_ids}
    roots = [node["id"] for node in nodes if node["id"] not in incoming]
    limitations: list[str] = []
    complete = True
    if not nodes:
        complete = False
        limitations.append("当前流程没有可发布的确定性步骤。")
    if any(edge["source"] not in node_ids or edge["target"] not in node_ids for edge in edges):
        complete = False
        limitations.append("部分流程连接指向不存在的步骤，发布门禁将拒绝该图。")
    return {
        "schema_version": 1,
        "id": f"control_flow:{flow_id}",
        "graph_kind": "control_flow",
        "title": f"{flow_item.get('title') or f'流程 {flow_id}'} 请求流程图",
        "subject_kind": "flow",
        "subject_id": flow_id,
        "roots": roots,
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(nodes, edges, complete=complete),
        "limitations": limitations,
    }


def _data_node(item: dict[str, Any]) -> dict[str, Any]:
    data_id = int(item["id"])
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else item
    return {
        "id": f"data:{data_id}",
        "stable_key": f"data-object:{data_id}",
        "kind": str(item.get("kind") or detail.get("kind") or "data_object"),
        "title": str(item.get("qualified_name") or detail.get("qualified_name") or data_id),
        "summary": item.get("summary") or detail.get("summary"),
        "reference_kind": "data_object",
        "reference_id": data_id,
        "certainty": "declared",
        "evidence_ids": _evidence_ids(detail.get("evidence")),
        "status": "resolved",
        "group_id": "data",
        "attributes": {},
    }


def _flow_reference_node(flow_id: int, flow_by_id: dict[int, dict[str, Any]]) -> dict[str, Any]:
    flow = flow_by_id.get(flow_id, {})
    detail = flow.get("detail") if isinstance(flow.get("detail"), dict) else flow
    return {
        "id": f"flow:{flow_id}",
        "stable_key": f"flow:{flow_id}",
        "kind": str(flow.get("entry_kind") or "flow"),
        "title": str(flow.get("title") or f"流程 {flow_id}"),
        "summary": flow.get("summary"),
        "reference_kind": "flow",
        "reference_id": flow_id,
        "certainty": "declared",
        "evidence_ids": _evidence_ids(detail.get("evidence")),
        "status": "resolved",
        "group_id": "flows",
        "attributes": {},
    }


def _access_semantics(access_kind: object) -> tuple[str, str]:
    normalized = str(access_kind or "unknown").lower()
    if normalized in {"read", "select", "query", "fetch"}:
        return "read", "data_to_flow"
    if normalized in {"write", "insert", "create", "update", "delete", "upsert", "merge"}:
        return "write", "flow_to_data"
    return "access", "unknown"


def build_data_lineage_graph(
    data_item: dict[str, Any], flow_by_id: dict[int, dict[str, Any]]
) -> dict[str, Any]:
    data_id = int(data_item["id"])
    detail = data_item.get("detail") if isinstance(data_item.get("detail"), dict) else data_item
    nodes_by_id = {f"data:{data_id}": _data_node(data_item)}
    edges: list[dict[str, Any]] = []
    limitations: list[str] = []
    unresolved = 0
    edge_occurrences: dict[str, int] = {}
    for usage in detail.get("usages", []):
        if not isinstance(usage, dict):
            continue
        flow_id = usage.get("flow_id")
        evidence = usage.get("evidence")
        evidence_ids = (
            [int(evidence["id"])]
            if isinstance(evidence, dict) and isinstance(evidence.get("id"), int)
            else []
        )
        kind, orientation = _access_semantics(usage.get("access_kind"))
        if isinstance(flow_id, int) and flow_id in flow_by_id:
            flow_node = _flow_reference_node(flow_id, flow_by_id)
        else:
            unresolved += 1
            unresolved_key = _stable_id(
                "unresolved-usage",
                data_id,
                usage.get("access_kind"),
                usage.get("fields", []),
                evidence_ids,
            )
            flow_node = {
                "id": f"unresolved:{unresolved_key}",
                "stable_key": unresolved_key,
                "kind": "unresolved_source",
                "title": "未归属到流程的数据访问",
                "summary": "分析发现了数据访问，但无法唯一绑定到一条请求或任务流程。",
                "reference_kind": None,
                "reference_id": None,
                "certainty": _certainty(usage.get("certainty")),
                "evidence_ids": evidence_ids,
                "status": "unresolved",
                "group_id": "unresolved",
                "attributes": {},
            }
        nodes_by_id[flow_node["id"]] = flow_node
        source, target = (
            (f"data:{data_id}", flow_node["id"])
            if orientation == "data_to_flow"
            else (flow_node["id"], f"data:{data_id}")
        )
        edges.append(
            {
                "id": _unique_id(
                    "data-access",
                    (
                        data_id,
                        flow_node["stable_key"],
                        kind,
                        usage.get("fields", []),
                        evidence_ids,
                    ),
                    edge_occurrences,
                ),
                "source": source,
                "target": target,
                "kind": kind,
                "label": str(usage.get("access_kind") or "unknown"),
                "certainty": _certainty(usage.get("certainty")),
                "evidence_ids": evidence_ids,
                "direction": "bidirectional" if orientation == "unknown" else "forward",
                "attributes": {
                    "access_kind": str(usage.get("access_kind") or "unknown"),
                    "fields": usage.get("fields", []),
                },
            }
        )
        if kind == "access":
            limitations.append("部分数据访问的读写方向无法从确定性事实中判定。")
    if unresolved:
        limitations.append(f"有 {unresolved} 条数据访问未能归属到具体流程。")
    if not edges:
        limitations.append("当前分析未发现可由证据证明的数据访问关系。")
    nodes = list(nodes_by_id.values())
    return {
        "schema_version": 1,
        "id": f"data_lineage:{data_id}",
        "graph_kind": "data_lineage",
        "title": f"{nodes_by_id[f'data:{data_id}']['title']} 数据流图",
        "subject_kind": "data_object",
        "subject_id": data_id,
        "roots": [f"data:{data_id}"],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(
            nodes,
            edges,
            complete=not limitations,
            unresolved=unresolved,
        ),
        "limitations": list(dict.fromkeys(limitations)),
    }


def _constraint_target(constraint: dict[str, Any]) -> str | None:
    target = constraint.get("target")
    return str(target) if isinstance(target, str) and target else None


def build_database_er_graph(
    subject: dict[str, Any], data_items: list[dict[str, Any]]
) -> dict[str, Any]:
    subject_id = int(subject["id"])
    by_name = {
        str(item.get("qualified_name") or item.get("detail", {}).get("qualified_name")): item
        for item in data_items
    }
    nodes_by_id = {f"data:{subject_id}": _data_node(subject)}
    edges: list[dict[str, Any]] = []
    unresolved = 0
    edge_occurrences: dict[str, int] = {}
    for source in data_items:
        source_detail = source.get("detail") if isinstance(source.get("detail"), dict) else source
        source_id = int(source["id"])
        for constraint in source_detail.get("constraints", []):
            if not isinstance(constraint, dict) or constraint.get("kind") != "foreign_key":
                continue
            target_name = _constraint_target(constraint)
            target = by_name.get(target_name or "")
            if source_id != subject_id and (target is None or int(target["id"]) != subject_id):
                continue
            nodes_by_id.setdefault(f"data:{source_id}", _data_node(source))
            if target is not None:
                target_id = int(target["id"])
                nodes_by_id.setdefault(f"data:{target_id}", _data_node(target))
                target_node_id = f"data:{target_id}"
            else:
                unresolved += 1
                target_node_id = f"unresolved:table:{_stable_id('target', target_name)}"
                nodes_by_id[target_node_id] = {
                    "id": target_node_id,
                    "stable_key": _stable_id(
                        "unresolved-table",
                        target_name,
                        constraint.get("name"),
                        constraint.get("columns", []),
                    ),
                    "kind": "unresolved_table",
                    "title": target_name or "未解析的外键目标",
                    "summary": "外键声明存在，但目标不在本次数据库采集范围内。",
                    "reference_kind": None,
                    "reference_id": None,
                    "certainty": "declared",
                    "evidence_ids": _evidence_ids(source_detail.get("evidence")),
                    "status": "unresolved",
                    "group_id": "unresolved",
                    "attributes": {},
                }
            edges.append(
                {
                    "id": _unique_id(
                        "foreign-key",
                        (
                            source_id,
                            constraint.get("name"),
                            target_name,
                            constraint.get("columns", []),
                            constraint.get("referred_columns", []),
                        ),
                        edge_occurrences,
                    ),
                    "source": f"data:{source_id}",
                    "target": target_node_id,
                    "kind": "foreign_key",
                    "label": str(constraint.get("name") or "外键"),
                    "certainty": "declared",
                    "evidence_ids": _evidence_ids(source_detail.get("evidence")),
                    "direction": "forward",
                    "attributes": {
                        "columns": constraint.get("columns", []),
                        "target": target_name,
                        "referred_columns": constraint.get("referred_columns", []),
                        "onupdate": constraint.get("onupdate"),
                        "ondelete": constraint.get("ondelete"),
                    },
                }
            )
    nodes = list(nodes_by_id.values())
    limitations = (
        [f"有 {unresolved} 条外键的目标不在本次数据库采集范围内。"] if unresolved else []
    )
    subject_detail = (
        subject.get("detail") if isinstance(subject.get("detail"), dict) else subject
    )
    definition_status = str(
        subject.get("definition_status") or subject_detail.get("definition_status") or "partial"
    )
    if definition_status not in {"complete", "known"}:
        limitations.append("当前数据定义并不完整，关系图可能缺少未采集到的约束。")
    return {
        "schema_version": 1,
        "id": f"database_er:{subject_id}",
        "graph_kind": "database_er",
        "title": f"{nodes_by_id[f'data:{subject_id}']['title']} 数据库关系图",
        "subject_kind": "data_object",
        "subject_id": subject_id,
        "roots": [f"data:{subject_id}"],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(
            nodes,
            edges,
            complete=not limitations,
            unresolved=unresolved,
        ),
        "limitations": limitations,
    }


def build_system_context_graph(
    *,
    project_id: int,
    project_name: str,
    flow_items: list[dict[str, Any]],
    data_items: list[dict[str, Any]],
) -> dict[str, Any]:
    visible_per_kind = 5
    ranked_flows, ranked_data = ranked_overview_items(flow_items, data_items)
    visible_flows = ranked_flows[:visible_per_kind]
    visible_data = ranked_data[:visible_per_kind]
    root_id = f"project:{project_id}"
    nodes: list[dict[str, Any]] = [
        _system_group_node(
            node_id=root_id,
            title=project_name,
            summary="本次固定分析快照中的系统上下文。",
            kind="project",
            project_id=project_id,
            group_id="system",
            role="system",
        )
    ]
    edges: list[dict[str, Any]] = []
    edge_occurrences: dict[str, int] = {}

    def add_containment(source: str, target: dict[str, Any]) -> None:
        edges.append(
            {
                "id": _unique_id(
                    "project-contains",
                    (project_id, source, target["stable_key"]),
                    edge_occurrences,
                ),
                "source": source,
                "target": target["id"],
                "kind": "contains",
                "label": None,
                "certainty": "declared",
                "evidence_ids": target["evidence_ids"],
                "direction": "forward",
                "attributes": {},
            }
        )

    if visible_flows:
        entry_layer = _system_group_node(
            node_id=f"system:{project_id}:entry-layer",
            title="入口与业务模块",
            summary="先按入口类型和稳定路径分组，再进入代表性业务流程。",
            kind="module",
            project_id=project_id,
            group_id=root_id,
            role="entry_layer",
        )
        nodes.append(entry_layer)
        add_containment(root_id, entry_layer)
        modules: dict[str, dict[str, Any]] = {}
        for item in visible_flows:
            module_key, module_title = _flow_module(item)
            module = modules.get(module_key)
            if module is None:
                module = _system_group_node(
                    node_id=f"system:{project_id}:module:{module_key}",
                    title=module_title,
                    summary="由入口类型和稳定路径片段确定的流程分组。",
                    kind="module",
                    project_id=project_id,
                    group_id=entry_layer["id"],
                    role="flow_module",
                )
                modules[module_key] = module
                nodes.append(module)
                add_containment(entry_layer["id"], module)
            flow_node = _flow_reference_node(int(item["id"]), {int(item["id"]): item})
            flow_node["group_id"] = module["id"]
            nodes.append(flow_node)
            add_containment(module["id"], flow_node)

    if visible_data:
        data_layer = _system_group_node(
            node_id=f"system:{project_id}:data-layer",
            title="数据与基础设施",
            summary="按数据库结构组织核心数据对象。",
            kind="database",
            project_id=project_id,
            group_id=root_id,
            role="data_layer",
        )
        nodes.append(data_layer)
        add_containment(root_id, data_layer)
        schemas: dict[str, dict[str, Any]] = {}
        for item in visible_data:
            schema_key, schema_title = _data_schema(item)
            schema = schemas.get(schema_key)
            if schema is None:
                schema = _system_group_node(
                    node_id=f"system:{project_id}:schema:{schema_key}",
                    title=schema_title,
                    summary="由数据对象限定名确定的数据库结构分组。",
                    kind="schema",
                    project_id=project_id,
                    group_id=data_layer["id"],
                    role="data_schema",
                )
                schemas[schema_key] = schema
                nodes.append(schema)
                add_containment(data_layer["id"], schema)
            data_node = _data_node(item)
            data_node["group_id"] = schema["id"]
            nodes.append(data_node)
            add_containment(schema["id"], data_node)

    flow_ids = {int(item["id"]) for item in visible_flows}
    visible_usage_edges = 0
    for data in visible_data:
        detail = data.get("detail") if isinstance(data.get("detail"), dict) else data
        for usage in detail.get("usages", []):
            if not isinstance(usage, dict) or usage.get("flow_id") not in flow_ids:
                continue
            flow_id = int(usage["flow_id"])
            kind, orientation = _access_semantics(usage.get("access_kind"))
            source, target = (
                (f"data:{data['id']}", f"flow:{flow_id}")
                if orientation == "data_to_flow"
                else (f"flow:{flow_id}", f"data:{data['id']}")
            )
            evidence = usage.get("evidence")
            edges.append(
                {
                    "id": _unique_id(
                        "context-access",
                        (
                            data["id"],
                            flow_id,
                            kind,
                            usage.get("fields", []),
                            (
                                int(evidence["id"])
                                if isinstance(evidence, dict)
                                and isinstance(evidence.get("id"), int)
                                else None
                            ),
                        ),
                        edge_occurrences,
                    ),
                    "source": source,
                    "target": target,
                    "kind": kind,
                    "label": str(usage.get("access_kind") or "unknown"),
                    "certainty": _certainty(usage.get("certainty")),
                    "evidence_ids": (
                        [int(evidence["id"])]
                        if isinstance(evidence, dict) and isinstance(evidence.get("id"), int)
                        else []
                    ),
                    "direction": "bidirectional" if orientation == "unknown" else "forward",
                    "attributes": {"access_kind": usage.get("access_kind", "unknown")},
                }
            )
            visible_usage_edges += 1

    external_candidates = [
        (flow, step)
        for flow in visible_flows
        for step in _external_steps(flow)
    ]
    for flow, step in external_candidates[:2]:
        flow_id = int(flow["id"])
        evidence_ids = _evidence_ids(step.get("evidence"))
        stable_key = str(
            step.get("stable_key")
            or _stable_id("external-boundary", flow_id, step.get("kind"), step.get("title"))
        )
        external_node = {
            "id": _stable_id("external", flow_id, stable_key),
            "stable_key": stable_key,
            "kind": "external",
            "title": str(step.get("title") or "外部系统调用"),
            "summary": step.get("summary") or "流程跨越当前系统边界。",
            "reference_kind": "flow",
            "reference_id": flow_id,
            "certainty": _certainty(step.get("certainty")),
            "evidence_ids": evidence_ids,
            "status": "external",
            "group_id": f"flow:{flow_id}",
            "attributes": {"boundary": True},
        }
        nodes.append(external_node)
        edges.append(
            {
                "id": _unique_id(
                    "context-call",
                    (flow_id, stable_key),
                    edge_occurrences,
                ),
                "source": f"flow:{flow_id}",
                "target": external_node["id"],
                "kind": "calls",
                "label": "调用外部边界",
                "certainty": _certainty(step.get("certainty")) if evidence_ids else "possible",
                "evidence_ids": evidence_ids,
                "direction": "forward",
                "attributes": {"boundary": True},
            }
        )

    total_usage_edges = sum(
        1
        for data in data_items
        for usage in (
            data.get("detail", {}).get("usages", [])
            if isinstance(data.get("detail"), dict)
            else data.get("usages", [])
        )
        if isinstance(usage, dict)
        and isinstance(usage.get("flow_id"), int)
        and usage["flow_id"] in {int(item["id"]) for item in flow_items}
    )
    omitted_objects = (len(flow_items) - len(visible_flows)) + (
        len(data_items) - len(visible_data)
    )
    omitted_external = max(0, len(external_candidates) - 2)
    truncated = omitted_objects > 0 or omitted_external > 0
    truncation_reason = None
    limitations: list[str] = []
    if truncated:
        truncation_reason = (
            "系统总图按层展示最多 5 条代表流程、5 个核心数据对象和 2 个外部边界；"
            "完整对象可从分类图索引继续查看。"
        )
        limitations.append(truncation_reason)
    if flow_items and data_items and total_usage_edges == 0:
        limitations.append(
            "当前分析未发现可由证据证明的流程到数据关系，流程层和数据层分别展示。"
        )
    return {
        "schema_version": 1,
        "id": f"system_context:{project_id}",
        "graph_kind": "system_context",
        "title": f"{project_name} 系统关系总图",
        "subject_kind": "project",
        "subject_id": project_id,
        "roots": [root_id],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(
            nodes,
            edges,
            complete=not limitations,
            total_nodes=len(nodes) + omitted_objects + omitted_external,
            total_edges=len(edges)
            + omitted_objects
            + omitted_external
            + max(0, total_usage_edges - visible_usage_edges),
            truncation_reason=truncation_reason,
        ),
        "limitations": limitations,
    }


def _system_group_node(
    *,
    node_id: str,
    title: str,
    summary: str,
    kind: str,
    project_id: int,
    group_id: str,
    role: str,
) -> dict[str, Any]:
    return {
        "id": node_id,
        "stable_key": node_id,
        "kind": kind,
        "title": title,
        "summary": summary,
        "reference_kind": "project",
        "reference_id": project_id,
        "certainty": "declared",
        "evidence_ids": [],
        "status": "resolved",
        "group_id": group_id,
        "attributes": {"synthetic_group": role != "system", "group_role": role},
    }


def _flow_module(flow: dict[str, Any]) -> tuple[str, str]:
    entry_kind = str(flow.get("entry_kind") or "other").lower()
    entry_label = "其他入口"
    for needles, label in (
        (("http", "route", "web"), "HTTP 接口"),
        (("schedule", "cron", "task", "job"), "任务与调度"),
        (("message", "event", "consumer", "queue"), "消息与事件"),
        (("cli", "shell", "command"), "命令与脚本"),
        (("database", "trigger"), "数据库触发"),
    ):
        if any(needle in entry_kind for needle in needles):
            entry_label = label
            break
    title = str(flow.get("title") or "")
    route_match = re.search(r"(?:GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+([^\s?]+)", title)
    route_segment = ""
    if route_match:
        segments = [
            segment
            for segment in route_match.group(1).split("/")
            if segment and not segment.startswith("{")
        ]
        while segments and (segments[0] == "api" or re.fullmatch(r"v\d+", segments[0])):
            segments.pop(0)
        route_segment = segments[0] if segments else "root"
    key_part = re.sub(r"[^a-z0-9_.-]+", "-", route_segment or entry_kind).strip("-")
    key = f"{entry_kind}:{key_part or 'other'}"
    return key, f"{entry_label} · {route_segment}" if route_segment else entry_label


def _data_schema(item: dict[str, Any]) -> tuple[str, str]:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else item
    qualified_name = str(item.get("qualified_name") or detail.get("qualified_name") or "")
    schema = qualified_name.split(".", 1)[0] if "." in qualified_name else "未分组"
    key = re.sub(r"[^a-zA-Z0-9_.-]+", "-", schema).strip("-") or "ungrouped"
    return key, f"数据库结构 · {schema}"


def _external_steps(flow: dict[str, Any]) -> list[dict[str, Any]]:
    detail = flow.get("detail") if isinstance(flow.get("detail"), dict) else flow
    return [
        step
        for step in detail.get("nodes", [])
        if isinstance(step, dict)
        and str(step.get("kind") or "").lower()
        in {"external", "external_call", "http_client", "message_emit", "message_publish"}
    ]


def build_graph_documents(
    *,
    project_id: int,
    project_name: str,
    flow_items: list[dict[str, Any]],
    data_items: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    flow_by_id = {int(item["id"]): item for item in flow_items}
    graphs = [
        build_system_context_graph(
            project_id=project_id,
            project_name=project_name,
            flow_items=flow_items,
            data_items=data_items,
        ),
        *(build_control_flow_graph(item) for item in flow_items),
        *(build_data_lineage_graph(item, flow_by_id) for item in data_items),
        *(build_database_er_graph(item, data_items) for item in data_items),
    ]
    index = {
        "schema_version": 1,
        "items": [_index_item(graph) for graph in graphs],
        "next_cursor": None,
        "limitation": None,
    }
    return index, graphs
