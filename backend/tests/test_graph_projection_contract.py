from __future__ import annotations

from copy import deepcopy

import pytest

from a_system.graph_projection import (
    build_control_flow_graph,
    build_data_lineage_graph,
    build_database_er_graph,
    build_graph_documents,
    build_system_context_graph,
)
from a_system.graph_validation import validate_graph_document
from a_system.schemas import GraphIndex


def _flow(identifier: int) -> dict[str, object]:
    return {
        "id": identifier,
        "title": f"流程 {identifier}",
        "entry_kind": "http_route",
        "summary": "处理请求",
        "detail": {
            "evidence": [{"id": 100 + identifier}],
            "nodes": [
                {
                    "id": 1,
                    "stable_key": f"flow-step:{identifier}:entry",
                    "kind": "entry",
                    "title": "接收请求",
                    "summary": "进入处理器",
                    "order": 1,
                    "certainty": "declared",
                    "inputs": ["request"],
                    "outputs": [],
                    "evidence": [{"id": 100 + identifier}],
                },
                {
                    "id": 2,
                    "stable_key": f"flow-step:{identifier}:return",
                    "kind": "return",
                    "title": "返回响应",
                    "summary": "完成请求",
                    "order": 2,
                    "certainty": "declared",
                    "inputs": [],
                    "outputs": ["response"],
                    "evidence": [{"id": 100 + identifier}],
                },
            ],
            "links": [
                {
                    "from": 1,
                    "to": 2,
                    "kind": "next",
                    "label": None,
                    "certainty": "declared",
                }
            ],
        },
    }


def _data(identifier: int, *, target: str | None = None) -> dict[str, object]:
    constraints = []
    if target is not None:
        constraints.append(
            {
                "name": "fk_parent",
                "kind": "foreign_key",
                "columns": ["parent_id"],
                "target": target,
                "referred_columns": ["id"],
                "onupdate": None,
                "ondelete": "CASCADE",
                "status": "enabled",
            }
        )
    return {
        "id": identifier,
        "kind": "db_table",
        "qualified_name": f"public.table_{identifier}",
        "summary": None,
        "detail": {
            "kind": "db_table",
            "qualified_name": f"public.table_{identifier}",
            "summary": None,
            "constraints": constraints,
            "usages": [],
            "evidence": [{"id": 200 + identifier}],
        },
    }


def test_control_flow_projection_preserves_stable_steps_and_is_reachable() -> None:
    graph = build_control_flow_graph(_flow(1))

    validated = validate_graph_document(graph, project_id=9, flow_ids={1}, data_ids=set())

    assert validated.roots == [validated.nodes[0].id]
    assert validated.nodes[0].stable_key == "flow-step:1:entry"
    assert validated.nodes[0].attributes["inputs"] == ["request"]
    assert validated.coverage.complete is True


def test_certain_non_synthetic_edge_requires_evidence() -> None:
    graph = build_control_flow_graph(_flow(1))
    graph["edges"][0]["evidence_ids"] = []

    with pytest.raises(ValueError, match="requires supporting evidence"):
        validate_graph_document(graph, project_id=9, flow_ids={1}, data_ids=set())


def test_inserting_unrelated_steps_does_not_change_existing_graph_ids() -> None:
    original = _flow(1)
    original_graph = build_control_flow_graph(original)
    original_node_ids = {node["stable_key"]: node["id"] for node in original_graph["nodes"]}
    original_edge_id = original_graph["edges"][0]["id"]

    modified = deepcopy(original)
    detail = modified["detail"]
    for node in detail["nodes"]:  # type: ignore[index]
        node["id"] += 1
    detail["nodes"].insert(  # type: ignore[index]
        0,
        {
            "id": 1,
            "stable_key": "flow-step:1:unrelated",
            "kind": "condition",
            "title": "无关检查",
            "summary": "新增但不改变原有步骤关系",
            "order": 0,
            "certainty": "declared",
            "inputs": [],
            "outputs": [],
            "evidence": [{"id": 999}],
        },
    )
    detail["links"][0]["from"] = 2  # type: ignore[index]
    detail["links"][0]["to"] = 3  # type: ignore[index]
    modified_graph = build_control_flow_graph(modified)
    modified_node_ids = {node["stable_key"]: node["id"] for node in modified_graph["nodes"]}

    assert modified_node_ids["flow-step:1:entry"] == original_node_ids["flow-step:1:entry"]
    assert modified_node_ids["flow-step:1:return"] == original_node_ids["flow-step:1:return"]
    assert modified_graph["edges"][0]["id"] == original_edge_id


def test_data_lineage_does_not_guess_unknown_access_direction() -> None:
    flow = _flow(1)
    data = _data(10)
    data["detail"]["usages"] = [  # type: ignore[index]
        {
            "access_kind": "unknown",
            "fields": [],
            "certainty": "unknown",
            "flow_id": 1,
            "evidence": {"id": 210},
        }
    ]

    graph = build_data_lineage_graph(data, {1: flow})
    validated = validate_graph_document(graph, project_id=9, flow_ids={1}, data_ids={10})

    assert validated.edges[0].kind == "access"
    assert validated.edges[0].direction == "bidirectional"
    assert validated.coverage.complete is False
    assert validated.limitations


def test_data_lineage_without_usage_does_not_claim_proven_completeness() -> None:
    data = _data(10)

    graph = build_data_lineage_graph(data, {})
    validated = validate_graph_document(graph, project_id=9, flow_ids=set(), data_ids={10})

    assert validated.edges == []
    assert validated.coverage.complete is False
    assert validated.limitations == ["当前分析未发现可由证据证明的数据访问关系。"]


def test_database_er_projection_preserves_foreign_key_column_mapping() -> None:
    parent = _data(10)
    child = _data(11, target="public.table_10")

    graph = build_database_er_graph(parent, [parent, child])
    validated = validate_graph_document(graph, project_id=9, flow_ids=set(), data_ids={10, 11})

    assert validated.edges[0].source == "data:11"
    assert validated.edges[0].target == "data:10"
    assert validated.edges[0].attributes["columns"] == ["parent_id"]
    assert validated.edges[0].attributes["referred_columns"] == ["id"]


def test_partial_database_definition_does_not_claim_complete_er_neighborhood() -> None:
    data = _data(10)
    data["definition_status"] = "partial"

    graph = build_database_er_graph(data, [data])
    validated = validate_graph_document(graph, project_id=9, flow_ids=set(), data_ids={10})

    assert validated.coverage.complete is False
    assert "数据定义并不完整" in validated.limitations[0]


def test_system_context_discloses_visible_budget_and_graph_index_is_complete() -> None:
    flows = [_flow(identifier) for identifier in range(1, 15)]
    data = [_data(identifier) for identifier in range(20, 34)]
    data[0]["detail"]["usages"] = [  # type: ignore[index]
        {
            "access_kind": "read",
            "fields": ["id"],
            "certainty": "certain",
            "flow_id": 9,
            "evidence": {"id": 220},
        }
    ]
    graph = build_system_context_graph(
        project_id=9,
        project_name="订单系统",
        flow_items=flows,
        data_items=data,
    )

    validated = validate_graph_document(
        graph,
        project_id=9,
        flow_ids={int(item["id"]) for item in flows},
        data_ids={int(item["id"]) for item in data},
    )
    assert validated.coverage.truncated is True
    assert validated.coverage.included_node_count <= 25
    assert validated.coverage.total_node_count > validated.coverage.included_node_count
    assert validated.limitations

    nodes = {node.id: node for node in validated.nodes}
    contains = {(edge.source, edge.target) for edge in validated.edges if edge.kind == "contains"}
    by_role = {
        str(node.attributes.get("group_role")): node
        for node in validated.nodes
        if node.attributes.get("group_role")
    }
    entry_layer = by_role["entry_layer"]
    flow_module = by_role["flow_module"]
    data_layer = by_role["data_layer"]
    data_schema = by_role["data_schema"]
    assert ("project:9", entry_layer.id) in contains
    assert (entry_layer.id, flow_module.id) in contains
    assert (flow_module.id, "flow:9") in contains
    assert ("project:9", data_layer.id) in contains
    assert (data_layer.id, data_schema.id) in contains
    assert (data_schema.id, "data:20") in contains
    assert nodes["flow:9"].group_id == flow_module.id
    assert nodes["data:20"].group_id == data_schema.id
    assert any(
        edge.kind == "read" and edge.source == "data:20" and edge.target == "flow:9"
        for edge in validated.edges
    )

    index, graphs = build_graph_documents(
        project_id=9,
        project_name="订单系统",
        flow_items=[flows[0]],
        data_items=[data[0]],
    )
    parsed_index = GraphIndex.model_validate(index)
    assert {item.graph_kind for item in parsed_index.items} == {
        "system_context",
        "control_flow",
        "data_lineage",
        "database_er",
    }
    assert {item.id for item in parsed_index.items} == {item["id"] for item in graphs}
    assert graphs[0]["coverage"]["complete"] is False
    assert "流程到数据关系" in graphs[0]["limitations"][0]


def test_system_context_places_evidence_backed_external_call_after_flow() -> None:
    flow = _flow(1)
    flow["detail"]["nodes"].append(  # type: ignore[index]
        {
            "id": 3,
            "stable_key": "flow-step:1:external",
            "kind": "external_call",
            "title": "调用支付网关",
            "summary": "请求外部退款接口",
            "certainty": "certain",
            "evidence": [{"id": 101}],
        }
    )

    graph = build_system_context_graph(
        project_id=9,
        project_name="订单系统",
        flow_items=[flow],
        data_items=[],
    )
    validated = validate_graph_document(graph, project_id=9, flow_ids={1}, data_ids=set())

    external = next(node for node in validated.nodes if node.kind == "external")
    assert external.status == "external"
    assert any(
        edge.kind == "calls" and edge.source == "flow:1" and edge.target == external.id
        for edge in validated.edges
    )
