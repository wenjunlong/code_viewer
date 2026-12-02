from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import yaml
from sqlalchemy import select

from a_system.database import SessionLocal
from a_system.database_capture import MetadataCapture
from a_system.models import FactObject, FactRelation


def _capture(*, unique_constraint: bool) -> MetadataCapture:
    refund = {
        "kind": "table",
        "schema": "business",
        "name": "refund",
        "qualified_name": "business.refund",
        "definition_status": "complete",
        "columns": [
            {"name": "id", "type": "BIGINT", "nullable": False},
            {"name": "order_id", "type": "BIGINT", "nullable": False},
            {"name": "request_no", "type": "TEXT", "nullable": False},
            {"name": "status", "type": "TEXT", "nullable": False},
        ],
        "primary_key": {"name": "refund_pkey", "constrained_columns": ["id"]},
        "foreign_keys": [
            {
                "name": "refund_order_id_fkey",
                "constrained_columns": ["order_id"],
                "referred_schema": "business",
                "referred_table": "orders",
                "referred_columns": ["id"],
            }
        ],
        "unique_constraints": (
            [{"name": "refund_request_no_uk", "column_names": ["request_no"]}]
            if unique_constraint
            else []
        ),
        "check_constraints": [],
        "indexes": [],
    }
    orders = {
        "kind": "table",
        "schema": "business",
        "name": "orders",
        "qualified_name": "business.orders",
        "definition_status": "complete",
        "columns": [{"name": "id", "type": "BIGINT", "nullable": False}],
        "primary_key": {"name": "orders_pkey", "constrained_columns": ["id"]},
        "foreign_keys": [],
        "unique_constraints": [
            {
                "name": "orders_tenant_order_uk",
                "column_names": ["tenant_id", "order_no"],
            }
        ],
        "check_constraints": [],
        "indexes": [],
    }
    reporting_orders = {
        **orders,
        "schema": "reporting",
        "qualified_name": "reporting.orders",
        "primary_key": {"name": "reporting_orders_pkey", "constrained_columns": ["id"]},
        "unique_constraints": [],
    }
    return MetadataCapture(
        database_version="17.0",
        status="complete",
        scopes=[
            {
                "schema": "business",
                "visible": True,
                "complete": True,
                "counts": {"tables": 2, "views": 0, "objects": 2},
                "failure_reason": None,
            },
            {
                "schema": "reporting",
                "visible": True,
                "complete": True,
                "counts": {"tables": 1, "views": 0, "objects": 1},
                "failure_reason": None,
            },
        ],
        objects=[orders, refund, reporting_orders],
        limitations=[],
    )


def _start_analysis(client, project_id: int, key: str) -> dict:  # type: ignore[no-untyped-def]
    response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": key},
        json={"reason": key, "generate_core_understanding": True},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _run_once() -> None:
    from a_system.worker import run_once

    assert run_once(worker_id="deterministic-chain-worker") is True


def _expected_title(stable_key: str) -> str:
    if ":java:method:" in stable_key:
        return stable_key.split(":java:method:", 1)[1].split("(", 1)[0]
    if ":mybatis:" in stable_key:
        return stable_key.split(":mybatis:", 1)[1]
    return stable_key


def _golden_page_gaps(
    client,  # type: ignore[no-untyped-def]
    project_id: int,
    sequence: int,
    expected_flows: dict,
    expected_data: dict,
) -> list[str]:
    headers = {"X-Publication-Sequence": str(sequence)}
    gaps: list[str] = []
    with SessionLocal() as session:
        facts = {
            item.stable_key: item
            for item in session.scalars(
                select(FactObject).where(FactObject.project_id == project_id)
            )
        }
        facts_by_id = {item.id: item for item in facts.values()}

    data_items = client.get(
        f"/api/v1/projects/{project_id}/data-objects?limit=200", headers=headers
    ).json()["data"]["items"]
    data_by_name = {item["qualified_name"]: item for item in data_items}
    for expected in expected_data["objects"]:
        fact = facts.get(expected["stable_key"])
        item = data_by_name.get(expected["qualified_name"])
        if fact is None or item is None or item["id"] != fact.id:
            gaps.append(f"missing golden data object {expected['stable_key']}")
            continue
        detail = client.get(
            f"/api/v1/projects/{project_id}/data-objects/{item['id']}", headers=headers
        ).json()["data"]
        actual_constraints = {value["name"] for value in detail["constraints"]}
        for constraint in expected.get("constraints", []):
            if constraint not in actual_constraints:
                gaps.append(f"{expected['stable_key']} is missing constraint {constraint}")
        actual_writers = {
            facts_by_id[value["step_id"]].stable_key
            for value in detail["usages"]
            if value.get("access_kind") in {"insert", "update", "delete"}
            and value.get("step_id") in facts_by_id
        }
        for writer in expected.get("known_writers", []):
            if writer not in actual_writers:
                gaps.append(f"{expected['stable_key']} is missing writer {writer}")
        if expected.get("must_not_receive_business_refund_mapper_usage") and any(
            key.startswith("repo:refund-service:mybatis:example.refund.RefundMapper.")
            for key in actual_writers
        ):
            gaps.append(f"{expected['stable_key']} received a forbidden refund mapper usage")

    for expected in expected_flows["flows"]:
        entry = facts.get(expected["entry"])
        if entry is None:
            gaps.append(f"missing golden flow entry {expected['entry']}")
            continue
        response = client.get(f"/api/v1/projects/{project_id}/flows/{entry.id}", headers=headers)
        if response.status_code != 200:
            gaps.append(f"missing golden flow {expected['stable_key']}")
            continue
        detail = response.json()["data"]
        titles = " ".join(str(node.get("title", "")) for node in detail["nodes"])
        for required in expected.get("must_include", []):
            if _expected_title(required) not in titles:
                gaps.append(f"{expected['stable_key']} is missing {required}")
        if expected.get("completion") and detail["completion_meaning"] is not None:
            completion = detail["completion_meaning"]
            for state in expected["completion"]:
                if state not in completion:
                    gaps.append(f"{expected['stable_key']} completion omits {state}")
    return gaps


def test_sql_to_table_relation_and_constraint_removal_invalidation(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    expected_path = (
        Path(__file__).resolve().parents[2] / "fixtures" / "expected" / "deterministic-chain.json"
    )
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    expected_root = expected_path.parent
    expected_flows = yaml.safe_load((expected_root / "flows.yaml").read_text(encoding="utf-8"))
    expected_data = yaml.safe_load(
        (expected_root / "data-objects.yaml").read_text(encoding="utf-8")
    )

    created = client.post(
        "/api/v1/projects",
        json={"slug": "deterministic-chain", "name": "Deterministic Chain"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    )
    assert repository.status_code == 201, repository.text
    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "fixture.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "FIXTURE_DB",
            "allowed_schemas": ["business", "reporting"],
        },
    )
    assert connection.status_code == 201, connection.text
    binding = client.patch(
        f"/api/v1/projects/{project_id}/repositories/{repository.json()['id']}",
        headers={"If-Match": '"1"'},
        json={"database_connection_id": connection.json()["id"]},
    )
    assert binding.status_code == 200, binding.text

    capture_state = {"value": _capture(unique_constraint=True)}
    monkeypatch.setattr(
        "a_system.worker.capture_postgresql_metadata",
        lambda _connection, _networks: capture_state["value"],
    )

    first_job = _start_analysis(client, project_id, "deterministic-chain-v1")
    _run_once()
    first_status = client.get(f"/api/v1/jobs/{first_job['id']}").json()
    assert first_status["status"] == "succeeded", first_status
    expected_objects = [
        json.loads(line)
        for line in (
            Path(__file__).resolve().parents[2] / "fixtures/expected/objects.jsonl"
        )
        .read_text(encoding="utf-8")
        .splitlines()[1:]
    ]
    expected_relations = [
        json.loads(line)
        for line in (
            Path(__file__).resolve().parents[2] / "fixtures/expected/relations.jsonl"
        )
        .read_text(encoding="utf-8")
        .splitlines()[1:]
    ]
    with SessionLocal() as session:
        facts = {
            fact.stable_key: fact
            for fact in session.scalars(
                select(FactObject).where(FactObject.project_id == project_id)
            )
        }
        missing_objects = {
            item["stable_key"]
            for item in expected_objects
            if item.get("required") and item["stable_key"] not in facts
        }
        assert not missing_objects, f"missing golden fact objects: {sorted(missing_objects)}"
        actual_relations = []
        for relation in session.scalars(
            select(FactRelation).where(FactRelation.input_id == first_status["input_id"])
        ):
            source = session.get(FactObject, relation.from_object_id)
            target = (
                session.get(FactObject, relation.to_object_id)
                if relation.to_object_id is not None
                else None
            )
            actual_relations.append(
                {
                    "from": source.stable_key if source is not None else None,
                    "to": target.stable_key if target is not None else None,
                    "unresolved_target": relation.unresolved_target,
                    "kind": relation.relation_kind,
                    "certainty": relation.certainty,
                    "access_kind": (relation.attributes or {}).get("access_kind"),
                }
            )

    def matches(
        expected_relation: dict[str, object], actual_relation: dict[str, object]
    ) -> bool:
        if actual_relation["from"] != expected_relation["from"]:
            return False
        if expected_relation.get("to") != actual_relation["to"]:
            return False
        if expected_relation.get("unresolved_target") != actual_relation["unresolved_target"]:
            return False
        if expected_relation.get("certainty") != actual_relation["certainty"]:
            return False
        if expected_relation["kind"] == "calls":
            return actual_relation["kind"] in {"java_call", "java_sql_call"}
        if expected_relation["kind"] == "reads":
            return (
                actual_relation["kind"] == "sql_table_reference"
                and actual_relation["access_kind"] == "read"
            )
        return actual_relation["kind"] == expected_relation["kind"]

    missing_relations = [
        item
        for item in expected_relations
        if item.get("required") and not any(matches(item, actual) for actual in actual_relations)
    ]
    forbidden_relations = [
        item
        for item in expected_relations
        if item.get("forbidden") and any(matches(item, actual) for actual in actual_relations)
    ]
    assert not missing_relations, f"missing golden fact relations: {missing_relations}"
    assert not forbidden_relations, f"forbidden golden fact relations: {forbidden_relations}"
    first_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    first_sequence = first_overview["publication_sequence"]
    golden_gaps = _golden_page_gaps(
        client, project_id, first_sequence, expected_flows, expected_data
    )
    assert not golden_gaps, "\n".join(golden_gaps)

    broken_flows = deepcopy(expected_flows)
    broken_flows["flows"][0]["must_include"].append("missing:golden:flow-node")
    assert _golden_page_gaps(client, project_id, first_sequence, broken_flows, expected_data)
    broken_data = deepcopy(expected_data)
    broken_data["objects"][0]["constraints"].append("missing_golden_constraint")
    assert _golden_page_gaps(client, project_id, first_sequence, expected_flows, broken_data)
    capability_status = {
        item["key"]: item["summary"] for item in first_overview["data"]["capabilities"]
    }
    assert capability_status["jdt_symbol_binding"] == "unsupported"
    assert capability_status["joern_call_graph"] == "unsupported"
    assert capability_status["incremental_analysis"] == "unsupported"
    limitations = " ".join(first_overview["data"]["limitations"])
    assert "JDT symbol binding" in limitations
    assert "Joern verified call-graph" in limitations
    assert "Selective incremental execution" in limitations
    first_data = client.get(
        f"/api/v1/projects/{project_id}/data-objects",
        headers={"X-Publication-Sequence": str(first_sequence)},
    ).json()["data"]["items"]
    refund = next(item for item in first_data if item["qualified_name"] == "business.refund")
    refund_detail = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(first_sequence)},
    ).json()["data"]
    assert expected["baseline"]["constraint"] in {
        item["name"] for item in refund_detail["constraints"]
    }

    gaps: list[str] = []
    usage = [
        item
        for item in refund_detail["usages"]
        if item["access_kind"] == expected["baseline"]["access_kind"]
    ]
    if not usage:
        gaps.append("MyBatis SQL was not connected to business.refund as a read usage")
    if not refund_detail["related_flows"]:
        gaps.append("business.refund has no reverse navigation to its execution flow")
    else:
        required_nodes = (
            "RefundService#requestRefund",
            "RefundMapper.findByRequestNo",
            "PaymentGateway#accept",
            "existing != null",
        )
        related_flow_texts = []
        for related_flow in refund_detail["related_flows"]:
            flow = client.get(
                f"/api/v1/projects/{project_id}/flows/{related_flow['id']}",
                headers={"X-Publication-Sequence": str(first_sequence)},
            ).json()["data"]
            related_flow_texts.append(
                " ".join(
                    f"{item['kind']} {item['title']} {item.get('summary') or ''}"
                    for item in flow["nodes"]
                )
            )
        if not any(
            all(required in node_text for required in required_nodes)
            for node_text in related_flow_texts
        ):
            gaps.append("no reverse-linked flow contains the complete deterministic refund chain")

    capture_state["value"] = _capture(unique_constraint=False)
    second_job = _start_analysis(client, project_id, "deterministic-chain-v2")
    _run_once()
    second_status = client.get(f"/api/v1/jobs/{second_job['id']}").json()
    assert second_status["status"] == "succeeded", second_status
    second_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    second_sequence = second_overview["publication_sequence"]
    assert second_sequence > first_sequence
    second_detail = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(second_sequence)},
    ).json()["data"]
    if expected["version_2"]["removed_constraint"] in {
        item["name"] for item in second_detail["constraints"]
    }:
        gaps.append("removed unique constraint remains visible in the new publication")
    changes = client.get(
        f"/api/v1/projects/{project_id}/changes",
        headers={"X-Publication-Sequence": str(second_sequence)},
    ).json()["data"]
    removal = [
        item
        for item in changes["items"]
        if item.get("change_kind") == expected["version_2"]["change_kind"]
        and expected["version_2"]["removed_constraint"] in item.get("description", "")
    ]
    if not removal:
        gaps.append("changes does not report removal of refund_request_no_uk")
    if changes.get("base_publication_sequence") != first_sequence:
        gaps.append("changes is not anchored to the previous publication")

    assert not gaps, "\n".join(gaps)

    unchanged_job = _start_analysis(client, project_id, "deterministic-chain-v2-repeat")
    _run_once()
    assert client.get(f"/api/v1/jobs/{unchanged_job['id']}").json()["status"] == "succeeded"
    unchanged_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    unchanged_sequence = unchanged_overview["publication_sequence"]
    unchanged_changes = client.get(
        f"/api/v1/projects/{project_id}/changes",
        headers={"X-Publication-Sequence": str(unchanged_sequence)},
    ).json()["data"]
    assert unchanged_changes["base_publication_sequence"] == second_sequence
    assert unchanged_changes["items"] == []
