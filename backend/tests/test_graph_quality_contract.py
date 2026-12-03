from __future__ import annotations

from copy import deepcopy

import pytest

from a_system.graph_validation import validate_graph_document
from a_system.publishing import _evidence_references


def _node(
    identifier: str,
    *,
    kind: str,
    reference_kind: str | None,
    reference_id: int | None,
    status: str = "resolved",
) -> dict[str, object]:
    return {
        "id": identifier,
        "stable_key": identifier,
        "kind": kind,
        "title": identifier,
        "summary": None,
        "reference_kind": reference_kind,
        "reference_id": reference_id,
        "certainty": "certain" if status == "resolved" else "unknown",
        "evidence_ids": [],
        "status": status,
    }


def _edge(
    identifier: str,
    source: str,
    target: str,
    *,
    kind: str = "next",
    attributes: dict[str, object] | None = None,
    certainty: str = "certain",
) -> dict[str, object]:
    return {
        "id": identifier,
        "source": source,
        "target": target,
        "kind": kind,
        "label": None,
        "certainty": certainty,
        "evidence_ids": [9001],
        "direction": "forward",
        "attributes": attributes or {},
    }


def _coverage(
    node_count: int,
    edge_count: int,
    *,
    complete: bool = True,
    unresolved_edge_count: int = 0,
) -> dict[str, object]:
    return {
        "complete": complete,
        "included_node_count": node_count,
        "total_node_count": node_count,
        "included_edge_count": edge_count,
        "total_edge_count": edge_count,
        "truncated": False,
        "truncation_reason": None,
        "unresolved_edge_count": unresolved_edge_count,
    }


def _control_flow() -> dict[str, object]:
    nodes = [
        _node("flow:20:node:1", kind="entry", reference_kind="flow", reference_id=20),
        _node("flow:20:node:2", kind="result", reference_kind="flow", reference_id=20),
    ]
    edges = [_edge("flow:20:edge:1:2:next", nodes[0]["id"], nodes[1]["id"])]
    return {
        "schema_version": 1,
        "id": "control_flow:20",
        "graph_kind": "control_flow",
        "title": "请求流程图",
        "subject_kind": "flow",
        "subject_id": 20,
        "roots": [nodes[0]["id"]],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(len(nodes), len(edges)),
        "limitations": [],
    }


def _data_lineage(*, access_kind: str = "read") -> dict[str, object]:
    data = _node("data:10", kind="data_object", reference_kind="data_object", reference_id=10)
    flow = _node("flow:20", kind="flow", reference_kind="flow", reference_id=20)
    source, target = (data, flow) if access_kind == "read" else (flow, data)
    edge = _edge(
        f"lineage:10:{access_kind}",
        str(source["id"]),
        str(target["id"]),
        kind=access_kind,
        attributes={"access_kind": access_kind, "fields": ["request_no"]},
    )
    return {
        "schema_version": 1,
        "id": "data_lineage:10",
        "graph_kind": "data_lineage",
        "title": "数据流图",
        "subject_kind": "data_object",
        "subject_id": 10,
        "roots": ["data:10"],
        "nodes": [data, flow],
        "edges": [edge],
        "coverage": _coverage(2, 1),
        "limitations": [],
    }


def _database_er(*, unresolved: bool = False) -> dict[str, object]:
    source = _node("data:10", kind="data_object", reference_kind="data_object", reference_id=10)
    target = _node(
        "unresolved:external.customer" if unresolved else "data:11",
        kind="unresolved_data_object" if unresolved else "data_object",
        reference_kind=None if unresolved else "data_object",
        reference_id=None if unresolved else 11,
        status="unresolved" if unresolved else "resolved",
    )
    edge = _edge(
        "er:10:customer_id:11:id",
        str(source["id"]),
        str(target["id"]),
        kind="foreign_key",
        attributes={"columns": ["customer_id"], "referred_columns": ["id"]},
        certainty="unknown" if unresolved else "declared",
    )
    return {
        "schema_version": 1,
        "id": "database_er:10",
        "graph_kind": "database_er",
        "title": "数据库关系图",
        "subject_kind": "data_object",
        "subject_id": 10,
        "roots": ["data:10"],
        "nodes": [source, target],
        "edges": [edge],
        "coverage": _coverage(
            2,
            1,
            complete=not unresolved,
            unresolved_edge_count=1 if unresolved else 0,
        ),
        "limitations": ["外键目标未解析，保留原始目标名称。"] if unresolved else [],
    }


def _validate(payload: dict[str, object]):
    return validate_graph_document(
        payload,
        project_id=1,
        flow_ids={20},
        data_ids={10, 11},
    )


def test_graph_rejects_dangling_edges() -> None:
    graph = _control_flow()
    graph["edges"][0]["target"] = "flow:20:node:missing"  # type: ignore[index]

    with pytest.raises(ValueError, match="missing node"):
        _validate(graph)


def test_certain_graph_edge_requires_evidence() -> None:
    graph = _control_flow()
    graph["edges"][0]["evidence_ids"] = []  # type: ignore[index]

    with pytest.raises(ValueError, match="certain graph edge requires supporting evidence"):
        _validate(graph)


def test_control_flow_allows_explicit_loop_self_edge() -> None:
    graph = _control_flow()
    node = graph["nodes"][0]  # type: ignore[index]
    graph["nodes"] = [node]
    graph["edges"] = [
        _edge(
            "flow:20:edge:1:1:loop",
            str(node["id"]),
            str(node["id"]),
            kind="loop",
        )
    ]
    graph["coverage"] = _coverage(1, 1)

    validated = _validate(graph)

    assert validated.edges[0].kind == "loop"


def test_control_flow_rejects_non_loop_self_edge() -> None:
    graph = _control_flow()
    edge = graph["edges"][0]  # type: ignore[index]
    edge["target"] = edge["source"]

    with pytest.raises(ValueError, match="self-loop"):
        _validate(graph)


@pytest.mark.parametrize("collection", ["nodes", "edges"])
def test_graph_rejects_duplicate_ids(collection: str) -> None:
    graph = _control_flow()
    graph[collection].append(deepcopy(graph[collection][0]))  # type: ignore[union-attr,index]
    count_key = "included_node_count" if collection == "nodes" else "included_edge_count"
    total_key = "total_node_count" if collection == "nodes" else "total_edge_count"
    graph["coverage"][count_key] += 1  # type: ignore[index,operator]
    graph["coverage"][total_key] += 1  # type: ignore[index,operator]

    with pytest.raises(ValueError, match=f"duplicate {collection[:-1]} ids"):
        _validate(graph)


def test_control_flow_rejects_unreachable_nodes() -> None:
    graph = _control_flow()
    graph["nodes"].append(  # type: ignore[union-attr]
        _node("flow:20:node:3", kind="error", reference_kind="flow", reference_id=20)
    )
    graph["coverage"]["included_node_count"] = 3  # type: ignore[index]
    graph["coverage"]["total_node_count"] = 3  # type: ignore[index]

    with pytest.raises(ValueError, match="unreachable"):
        _validate(graph)


def test_empty_graph_is_valid_only_with_an_explicit_limitation() -> None:
    graph = _control_flow()
    graph["roots"] = []
    graph["nodes"] = []
    graph["edges"] = []
    graph["coverage"] = _coverage(0, 0, complete=False)
    graph["limitations"] = ["没有可由当前分析能力证明的流程节点。"]

    validated = _validate(graph)

    assert validated.nodes == []
    assert validated.limitations


def test_empty_graph_without_a_limitation_is_rejected() -> None:
    graph = _control_flow()
    graph["roots"] = []
    graph["nodes"] = []
    graph["edges"] = []
    graph["coverage"] = _coverage(0, 0, complete=False)

    with pytest.raises(ValueError, match="empty graph"):
        _validate(graph)


@pytest.mark.parametrize("access_kind", ["read", "write"])
def test_data_lineage_accepts_canonical_read_and_write_direction(access_kind: str) -> None:
    graph = _data_lineage(access_kind=access_kind)

    validated = _validate(graph)

    assert validated.edges[0].attributes["access_kind"] == access_kind


@pytest.mark.parametrize("access_kind", ["read", "write"])
def test_data_lineage_rejects_reversed_read_and_write_direction(access_kind: str) -> None:
    graph = _data_lineage(access_kind=access_kind)
    edge = graph["edges"][0]  # type: ignore[index]
    edge["source"], edge["target"] = edge["target"], edge["source"]

    with pytest.raises(ValueError, match=f"{access_kind} edge"):
        _validate(graph)


def test_unknown_access_is_not_promoted_to_a_directed_write() -> None:
    graph = _data_lineage(access_kind="write")
    edge = graph["edges"][0]  # type: ignore[index]
    edge["kind"] = "access"
    edge["attributes"]["access_kind"] = "unknown"

    with pytest.raises(ValueError, match="must not imply"):
        _validate(graph)


def test_database_er_requires_foreign_key_column_mapping() -> None:
    graph = _database_er()
    graph["edges"][0]["attributes"] = {}  # type: ignore[index]

    with pytest.raises(ValueError, match="column mapping"):
        _validate(graph)


def test_database_er_allows_declared_self_referencing_foreign_key() -> None:
    graph = _database_er()
    graph["edges"][0]["target"] = graph["edges"][0]["source"]  # type: ignore[index]

    validated = _validate(graph)

    assert validated.edges[0].source == validated.edges[0].target == "data:10"


def test_database_er_rejects_mismatched_composite_foreign_key_columns() -> None:
    graph = _database_er()
    graph["edges"][0]["attributes"] = {  # type: ignore[index]
        "columns": ["tenant_id", "customer_id"],
        "referred_columns": ["id"],
    }

    with pytest.raises(ValueError, match="column mapping"):
        _validate(graph)


def test_database_er_preserves_unresolved_target_with_explicit_limitation() -> None:
    graph = _database_er(unresolved=True)

    validated = _validate(graph)

    assert validated.nodes[1].status == "unresolved"
    assert validated.coverage.unresolved_edge_count == 1
    assert validated.limitations == ["外键目标未解析，保留原始目标名称。"]


def test_large_control_flow_keeps_all_200_nodes_without_silent_truncation() -> None:
    nodes = [
        _node(
            f"flow:20:node:{index}",
            kind="entry" if index == 0 else "result" if index == 199 else "step",
            reference_kind="flow",
            reference_id=20,
        )
        for index in range(200)
    ]
    edges = [
        _edge(
            f"flow:20:edge:{index}:{index + 1}:next",
            str(nodes[index]["id"]),
            str(nodes[index + 1]["id"]),
        )
        for index in range(199)
    ]
    graph = {
        "schema_version": 1,
        "id": "control_flow:20",
        "graph_kind": "control_flow",
        "title": "大型请求流程图",
        "subject_kind": "flow",
        "subject_id": 20,
        "roots": [nodes[0]["id"]],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(200, 199),
        "limitations": [],
    }

    validated = _validate(graph)

    assert len(validated.nodes) == 200
    assert len(validated.edges) == 199
    assert validated.coverage.complete is True


def test_graph_evidence_ids_are_collected_for_publication_input_validation() -> None:
    graph = _control_flow()
    graph["nodes"][0]["evidence_ids"] = [101]  # type: ignore[index]
    graph["edges"][0]["evidence_ids"] = [102]  # type: ignore[index]

    assert _evidence_references(graph) == [("current", 101), ("current", 102)]


def _system_context(node_count: int) -> dict[str, object]:
    nodes = [
        _node(
            "project:1" if index == 0 else f"project:1:node:{index}",
            kind="project" if index == 0 else "flow",
            reference_kind="project" if index == 0 else "flow",
            reference_id=1 if index == 0 else 20,
        )
        for index in range(node_count)
    ]
    edges = [
        _edge(
            f"system:1:edge:0:{index}",
            str(nodes[0]["id"]),
            str(nodes[index]["id"]),
            kind="contains",
        )
        for index in range(1, node_count)
    ]
    return {
        "schema_version": 1,
        "id": "system_context:1",
        "graph_kind": "system_context",
        "title": "系统关系图",
        "subject_kind": "project",
        "subject_id": 1,
        "roots": [nodes[0]["id"]],
        "nodes": nodes,
        "edges": edges,
        "coverage": _coverage(len(nodes), len(edges)),
        "limitations": [],
    }


def test_system_context_over_visible_budget_requires_explicit_truncation() -> None:
    graph = _system_context(31)

    with pytest.raises(ValueError, match="visible node budget"):
        _validate(graph)

    graph["coverage"] = {
        **_coverage(31, 30, complete=False),
        "total_node_count": 40,
        "total_edge_count": 39,
        "truncated": True,
        "truncation_reason": "系统关系超过首屏预算，已保留代表节点。",
    }
    graph["limitations"] = ["还有 9 个节点和 9 条关系可按需展开。"]

    validated = _validate(graph)

    assert validated.coverage.truncated is True
    assert validated.coverage.total_node_count == 40
