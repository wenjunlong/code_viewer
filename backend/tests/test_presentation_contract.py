from __future__ import annotations

import pytest
from pydantic import ValidationError

from a_system.presentation import (
    build_understanding_map,
    ranked_overview_items,
    understanding_candidates,
)
from a_system.schemas import UnderstandingMap
from a_system.source_adapters import localized_diagnostic, require_zh_user_text


def _flow(identifier: int, *, status: str, kind: str, nodes: int) -> dict[str, object]:
    return {
        "id": identifier,
        "title": f"flow-{identifier}",
        "entry_kind": kind,
        "understanding_status": status,
        "detail": {"nodes": [{}] * nodes, "evidence": [{}]},
    }


def _data(identifier: int, *, status: str, usages: int, columns: int) -> dict[str, object]:
    return {
        "id": identifier,
        "qualified_name": f"public.table_{identifier}",
        "understanding_status": status,
        "detail": {"usages": [{}] * usages, "columns": [{}] * columns},
    }


def test_representative_items_are_ranked_by_understanding_and_explanatory_value() -> None:
    flows, data = ranked_overview_items(
        [
            _flow(1, status="missing", kind="http_route", nodes=20),
            _flow(2, status="valid", kind="scheduled_job", nodes=2),
            _flow(3, status="valid", kind="http_route", nodes=1),
        ],
        [
            _data(10, status="missing", usages=20, columns=20),
            _data(11, status="valid", usages=1, columns=2),
            _data(12, status="valid", usages=3, columns=1),
        ],
    )

    assert [item["id"] for item in flows] == [3, 2, 1]
    assert [item["id"] for item in data] == [12, 11, 10]


def test_understanding_map_is_complete_chinese_and_bound_to_real_targets() -> None:
    document = build_understanding_map(
        project_name="订单系统",
        repository_names=["order-api", "order-worker"],
        flow_items=[_flow(1, status="valid", kind="http_route", nodes=3)],
        data_items=[_data(10, status="valid", usages=2, columns=5)],
        total_flow_count=35,
        total_data_count=29,
        capability_count=8,
        limitation_count=2,
    )

    validated = UnderstandingMap.model_validate(document)
    assert [layer.key for layer in validated.layers] == [
        "system",
        "flows",
        "data",
        "evidence",
    ]
    assert validated.layers[1].target_ids == [1]
    assert validated.layers[2].target_ids == [10]
    assert "35 条流程" in validated.layers[1].summary
    assert "29 个数据对象" in validated.layers[2].summary
    assert all(
        any("\u4e00" <= char <= "\u9fff" for char in layer.summary) for layer in validated.layers
    )


def test_model_candidates_interleave_flows_and_data_under_small_budgets() -> None:
    candidates = understanding_candidates(
        [_flow(1, status="missing", kind="http_route", nodes=3)],
        [_data(10, status="missing", usages=2, columns=5)],
    )

    assert [(kind, item["id"]) for kind, item in candidates] == [
        ("flow", 1),
        ("data_object", 10),
    ]

    capped = understanding_candidates(
        [_flow(item, status="missing", kind="http_route", nodes=item) for item in range(1, 5)],
        [_data(item, status="missing", usages=item, columns=item) for item in range(10, 14)],
    )
    assert len(capped) == 6
    assert [kind for kind, _item in capped] == [
        "flow",
        "data_object",
        "flow",
        "data_object",
        "flow",
        "data_object",
    ]


def test_understanding_map_rejects_incomplete_layers() -> None:
    document = build_understanding_map(
        project_name="订单系统",
        repository_names=["order-api"],
        flow_items=[],
        data_items=[],
        total_flow_count=0,
        total_data_count=0,
        capability_count=1,
        limitation_count=0,
    )
    document["layers"] = document["layers"][:3]

    with pytest.raises(ValidationError):
        UnderstandingMap.model_validate(document)


def test_user_facing_text_requires_chinese_but_preserves_raw_diagnostics() -> None:
    with pytest.raises(ValueError):
        require_zh_user_text("English-only explanation", "example")

    diagnostic = localized_diagnostic("Tree-sitter failed for Foo.bar")
    assert diagnostic == "原始技术诊断：Tree-sitter failed for Foo.bar"
