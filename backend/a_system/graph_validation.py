from __future__ import annotations

from collections import deque
from typing import Any

from pydantic import ValidationError

from .schemas import GraphDocument

SYSTEM_CONTEXT_VISIBLE_NODE_BUDGET = 25


def _reachable(roots: list[str], edges: list[dict[str, Any]]) -> set[str]:
    adjacency: dict[str, list[str]] = {}
    for edge in edges:
        adjacency.setdefault(str(edge["source"]), []).append(str(edge["target"]))
    seen = set(roots)
    queue = deque(roots)
    while queue:
        current = queue.popleft()
        for target in adjacency.get(current, []):
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return seen


def validate_graph_document(
    payload: dict[str, Any],
    *,
    project_id: int,
    flow_ids: set[int],
    data_ids: set[int],
) -> GraphDocument:
    """Validate graph semantics that cannot be expressed by the Pydantic shape alone."""
    try:
        graph = GraphDocument.model_validate(payload)
    except ValidationError as exc:
        raise ValueError("graph document does not match its schema") from exc

    expected_id = f"{graph.graph_kind}:{graph.subject_id}"
    if graph.id != expected_id:
        raise ValueError("graph id does not match its kind and subject")

    node_ids = [node.id for node in graph.nodes]
    edge_ids = [edge.id for edge in graph.edges]
    if len(node_ids) != len(set(node_ids)):
        raise ValueError("graph contains duplicate node ids")
    if len(edge_ids) != len(set(edge_ids)):
        raise ValueError("graph contains duplicate edge ids")
    node_by_id = {node.id: node for node in graph.nodes}
    if graph.nodes and (not graph.roots or len(graph.roots) != len(set(graph.roots))):
        raise ValueError("non-empty graph must have unique roots")
    if not graph.nodes and (graph.roots or not graph.limitations or graph.coverage.complete):
        raise ValueError("empty graph must have no roots and must disclose its limitation")
    if not set(graph.roots).issubset(node_by_id):
        raise ValueError("graph root references a missing node")
    for edge in graph.edges:
        if edge.source not in node_by_id or edge.target not in node_by_id:
            raise ValueError("graph edge references a missing node")
        allows_database_self_reference = (
            graph.graph_kind == "database_er"
            and edge.kind in {"foreign_key", "view_dependency"}
        )
        if (
            edge.source == edge.target
            and edge.kind != "loop"
            and not allows_database_self_reference
        ):
            raise ValueError("only an explicit loop edge may be a self-loop")
        is_synthetic_containment = graph.graph_kind == "system_context" and edge.kind == "contains"
        if (
            edge.certainty in {"certain", "declared"}
            and not edge.evidence_ids
            and not is_synthetic_containment
        ):
            raise ValueError("certain graph edge requires supporting evidence")

    for node in graph.nodes:
        allowed = {
            "project": {project_id},
            "flow": flow_ids,
            "data_object": data_ids,
        }
        if (
            node.reference_kind is not None
            and node.reference_id not in allowed[node.reference_kind]
        ):
            raise ValueError("graph node references an object outside its publication")

    expected_subjects = {
        "project": {project_id},
        "flow": flow_ids,
        "data_object": data_ids,
    }
    if graph.subject_id not in expected_subjects[graph.subject_kind]:
        raise ValueError("graph subject is outside its publication")
    expected_subject_kind = {
        "system_context": "project",
        "control_flow": "flow",
        "data_lineage": "data_object",
        "database_er": "data_object",
    }[graph.graph_kind]
    if graph.subject_kind != expected_subject_kind:
        raise ValueError("graph subject kind does not match graph kind")
    allowed_edge_kinds = {
        "system_context": {"contains", "calls", "read", "write", "access"},
        "control_flow": {
            "next",
            "call",
            "condition",
            "loop",
            "error",
            "async",
            "data_usage",
        },
        "data_lineage": {
            "read",
            "write",
            "access",
            "insert",
            "update",
            "delete",
            "emit",
            "consume",
            "transform",
        },
        "database_er": {"foreign_key", "view_dependency"},
    }[graph.graph_kind]
    if any(edge.kind not in allowed_edge_kinds for edge in graph.edges):
        raise ValueError("graph contains an unsupported edge kind")

    coverage = graph.coverage
    if coverage.included_node_count != len(graph.nodes):
        raise ValueError("graph node coverage count is inconsistent")
    if coverage.included_edge_count != len(graph.edges):
        raise ValueError("graph edge coverage count is inconsistent")
    if coverage.total_node_count < coverage.included_node_count:
        raise ValueError("graph total node count is smaller than included count")
    if coverage.total_edge_count < coverage.included_edge_count:
        raise ValueError("graph total edge count is smaller than included count")
    if coverage.truncated != (coverage.truncation_reason is not None):
        raise ValueError("graph truncation state and reason are inconsistent")
    if coverage.truncated and (
        coverage.total_node_count == coverage.included_node_count
        and coverage.total_edge_count == coverage.included_edge_count
    ):
        raise ValueError("truncated graph must disclose omitted nodes or edges")
    unresolved_nodes = {node.id for node in graph.nodes if node.status == "unresolved"}
    unresolved_edges = sum(
        edge.source in unresolved_nodes or edge.target in unresolved_nodes for edge in graph.edges
    )
    if coverage.unresolved_edge_count != unresolved_edges:
        raise ValueError("graph unresolved edge count is inconsistent")
    if coverage.complete and (coverage.truncated or unresolved_edges or graph.limitations):
        raise ValueError("complete graph cannot be truncated, unresolved, or limited")

    if graph.graph_kind in {"system_context", "control_flow"}:
        if _reachable(graph.roots, [edge.model_dump() for edge in graph.edges]) != set(node_ids):
            raise ValueError("rooted graph contains unreachable nodes")
    if graph.graph_kind == "control_flow":
        if any(
            node.reference_kind != "flow" or node.reference_id != graph.subject_id
            for node in graph.nodes
        ):
            raise ValueError("control flow contains a node from another flow")
        if any(edge.direction != "forward" for edge in graph.edges):
            raise ValueError("control flow edges must point forward")
    elif graph.graph_kind == "data_lineage":
        expected_root = f"data:{graph.subject_id}"
        if graph.roots != [expected_root]:
            raise ValueError("data lineage root must be its subject data object")
        for edge in graph.edges:
            source = node_by_id[edge.source]
            target = node_by_id[edge.target]
            if edge.kind != "access" and edge.direction != "forward":
                raise ValueError("data lineage edges must use source-to-target direction")
            if edge.kind == "read" and source.reference_kind != "data_object":
                raise ValueError("data lineage read edge must start at a data object")
            if edge.kind == "write" and target.reference_kind != "data_object":
                raise ValueError("data lineage write edge must end at a data object")
            if edge.kind == "access" and edge.direction != "bidirectional":
                raise ValueError("unknown data access must not imply a read or write direction")
    elif graph.graph_kind == "database_er":
        if graph.roots != [f"data:{graph.subject_id}"]:
            raise ValueError("database ER root must be its subject data object")
        for edge in graph.edges:
            source = node_by_id[edge.source]
            target = node_by_id[edge.target]
            if source.reference_kind != "data_object":
                raise ValueError("database relationship must start at a data object")
            if target.reference_kind not in {"data_object", None}:
                raise ValueError("database relationship has an invalid target")
            if edge.direction != "forward":
                raise ValueError("database relationship must point to the referenced object")
            if edge.kind == "view_dependency":
                continue
            columns = edge.attributes.get("columns")
            referred_columns = edge.attributes.get("referred_columns")
            if (
                not isinstance(columns, list)
                or not columns
                or not isinstance(referred_columns, list)
                or not referred_columns
                or len(columns) != len(referred_columns)
            ):
                raise ValueError("database foreign key column mapping is incomplete")
    elif graph.graph_kind == "system_context":
        if graph.roots != [f"project:{project_id}"]:
            raise ValueError("system context root must be its project")
        if (
            len(graph.nodes) > SYSTEM_CONTEXT_VISIBLE_NODE_BUDGET
            and not graph.coverage.truncated
        ):
            raise ValueError("system context exceeds its visible node budget")
        for edge in graph.edges:
            source = node_by_id[edge.source]
            target = node_by_id[edge.target]
            if edge.kind == "contains" and source.reference_kind != "project":
                raise ValueError("system containment edge must start at the project")
            if edge.kind == "read" and source.reference_kind != "data_object":
                raise ValueError("system read edge must start at a data object")
            if edge.kind == "write" and target.reference_kind != "data_object":
                raise ValueError("system write edge must end at a data object")
            if edge.kind == "access" and edge.direction != "bidirectional":
                raise ValueError("unknown system access must not imply a direction")

    return graph
