from __future__ import annotations

from typing import Any

LAYER_ORDER = ("system", "flows", "data", "evidence")


def _flow_score(item: dict[str, Any]) -> tuple[int, int, int, str]:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    entry_priority = {
        "http_route": 4,
        "message_consumer": 3,
        "scheduled_job": 2,
    }.get(str(item.get("entry_kind")), 1)
    return (
        int(item.get("understanding_status") == "valid"),
        entry_priority,
        len(detail.get("nodes", [])) + len(detail.get("evidence", [])),
        str(item.get("title", "")),
    )


def _data_score(item: dict[str, Any]) -> tuple[int, int, int, str]:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    return (
        int(item.get("understanding_status") == "valid"),
        len(detail.get("related_flows", [])) + len(detail.get("usages", [])),
        len(detail.get("constraints", [])) + len(detail.get("columns", [])),
        str(item.get("qualified_name", "")),
    )


def ranked_overview_items(
    flow_items: list[dict[str, Any]], data_items: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select useful entry points without changing the complete indexes."""
    return (
        sorted(flow_items, key=_flow_score, reverse=True)[:20],
        sorted(data_items, key=_data_score, reverse=True)[:20],
    )


def understanding_candidates(
    flow_items: list[dict[str, Any]],
    data_items: list[dict[str, Any]],
    *,
    per_kind_limit: int = 3,
) -> list[tuple[str, dict[str, Any]]]:
    """Interleave representative flows and data so either kind cannot consume the budget."""
    ranked_flows, ranked_data = ranked_overview_items(flow_items, data_items)
    result: list[tuple[str, dict[str, Any]]] = []
    for index in range(max(len(ranked_flows), len(ranked_data), 0)):
        if index < min(len(ranked_flows), per_kind_limit):
            result.append(("flow", ranked_flows[index]))
        if index < min(len(ranked_data), per_kind_limit):
            result.append(("data_object", ranked_data[index]))
    return result


def build_understanding_map(
    *,
    project_name: str,
    repository_names: list[str],
    flow_items: list[dict[str, Any]],
    data_items: list[dict[str, Any]],
    total_flow_count: int,
    total_data_count: int,
    capability_count: int,
    limitation_count: int,
) -> dict[str, Any]:
    """Build the stable progressive-disclosure contract used by every project."""
    repository_scope = "、".join(repository_names[:3]) or "当前项目输入"
    if len(repository_names) > 3:
        repository_scope += f" 等 {len(repository_names)} 个仓库"
    flow_ids = [int(item["id"]) for item in flow_items[:3]]
    data_ids = [int(item["id"]) for item in data_items[:3]]
    return {
        "schema_version": 1,
        "reading_direction": "top_down",
        "layers": [
            {
                "key": "system",
                "order": 1,
                "title": "先明确系统范围",
                "summary": f"{project_name}，本次理解基于 {repository_scope} 的固定快照。",
                "target_kind": None,
                "target_ids": [],
            },
            {
                "key": "flows",
                "order": 2,
                "title": "再沿关键流程理解行为",
                "summary": f"共识别 {total_flow_count} 条流程，先从代表性入口建立主线。",
                "target_kind": "flow",
                "target_ids": flow_ids,
            },
            {
                "key": "data",
                "order": 3,
                "title": "然后用数据结构解释流程",
                "summary": f"共识别 {total_data_count} 个数据对象，结合约束、使用和关系核对理解。",
                "target_kind": "data_object",
                "target_ids": data_ids,
            },
            {
                "key": "evidence",
                "order": 4,
                "title": "最后核对证据与边界",
                "summary": f"公开 {capability_count} 项分析能力与 {limitation_count} 项已知边界。",
                "target_kind": None,
                "target_ids": [],
            },
        ],
    }
