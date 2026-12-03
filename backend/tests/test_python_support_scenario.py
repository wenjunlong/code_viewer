from __future__ import annotations

from pathlib import Path

from sqlalchemy import delete, select

from a_system.config import get_settings
from a_system.database import SessionLocal
from a_system.database_capture import MetadataCapture
from a_system.models import FactObject, FactRelation, ReadDocument


def _capture() -> MetadataCapture:
    return MetadataCapture(
        database_version="17.0",
        status="complete",
        scopes=[
            {
                "schema": "business",
                "visible": True,
                "complete": True,
                "counts": {"tables": 1, "views": 0, "objects": 1},
                "failure_reason": None,
            }
        ],
        objects=[
            {
                "kind": "table",
                "schema": "business",
                "name": "refund",
                "qualified_name": "business.refund",
                "definition_status": "complete",
                "columns": [
                    {"name": "id", "type": "BIGINT", "nullable": False},
                    {"name": "request_no", "type": "TEXT", "nullable": False},
                    {"name": "status", "type": "TEXT", "nullable": False},
                ],
                "primary_key": {"name": "refund_pkey", "constrained_columns": ["id"]},
                "foreign_keys": [],
                "unique_constraints": [
                    {"name": "refund_request_no_uk", "column_names": ["request_no"]}
                ],
                "check_constraints": [],
                "indexes": [],
            }
        ],
        limitations=[],
    )


def test_fastapi_sqlalchemy_repository_publishes_evidenced_flow_and_table_usage(
    client, python_source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    created = client.post(
        "/api/v1/projects",
        json={"slug": "python-refund-service", "name": "Python Refund Service"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "python-refund-service", "local_path": str(python_source_repository)},
    )
    assert repository.status_code == 201, repository.text
    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "fixture.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "PYTHON_FIXTURE_DB",
            "allowed_schemas": ["business"],
        },
    )
    assert connection.status_code == 201, connection.text
    binding = client.patch(
        f"/api/v1/projects/{project_id}/repositories/{repository.json()['id']}",
        headers={"If-Match": '"1"'},
        json={"database_connection_id": connection.json()["id"]},
    )
    assert binding.status_code == 200, binding.text
    monkeypatch.setattr(
        "a_system.worker.capture_postgresql_metadata", lambda _connection, _networks: _capture()
    )

    import a_system.worker as worker_module

    monkeypatch.setattr(worker_module, "ANALYSIS_CONTRACT_REVISION", 3)
    queued = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "python-fastapi-sqlalchemy-v1"},
        json={"reason": "Python acceptance fixture", "generate_core_understanding": False},
    )
    assert queued.status_code == 202, queued.text
    assert worker_module.run_once(worker_id="python-support-scenario-v3") is True
    old_job = client.get(f"/api/v1/jobs/{queued.json()['id']}").json()
    assert old_job["status"] == "succeeded", old_job

    monkeypatch.setattr(worker_module, "ANALYSIS_CONTRACT_REVISION", 4)
    upgraded = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "python-fastapi-sqlalchemy-v1-contract-4"},
        json={"reason": "Python contract upgrade", "generate_core_understanding": False},
    )
    assert upgraded.status_code == 202, upgraded.text
    assert worker_module.run_once(worker_id="python-support-scenario-v4") is True
    job = client.get(f"/api/v1/jobs/{upgraded.json()['id']}").json()
    assert job["status"] == "succeeded", job
    assert job["input_id"] != old_job["input_id"]
    assert job["progress"].get("analysis_mode") != "identical_input_reuse"

    overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    sequence = overview["publication_sequence"]
    capabilities = {
        item["key"]: item["summary"] for item in overview["data"]["capabilities"]
    }
    assert capabilities["python_ast"] == "available"
    assert capabilities["sqlalchemy_declarative"] == "available"
    limitations = " ".join(overview["data"]["limitations"]).casefold()
    assert "dynamic" in limitations and "python" in limitations

    with SessionLocal() as session:
        facts = {
            item.stable_key: item
            for item in session.scalars(
                select(FactObject).where(FactObject.project_id == project_id)
            )
        }
        assert any(
            key.startswith("repo:python-refund-service:python:function:")
            and "request_refund" in key
            for key in facts
        )
        assert any(
            key.startswith("repo:python-refund-service:sqlalchemy:")
            and key.endswith("app.models.Refund")
            for key in facts
        )
        assert not any(
            key.startswith("repo:python-refund-service:sqlalchemy:")
            and key.endswith("PlainRecord")
            for key in facts
        )
        assert not any(
            ":orm:" in key
            and any(
                name in key
                for name in (
                    "custom_select",
                    "custom_add",
                    "custom_session_query",
                    "ambiguous_model",
                )
            )
            for key in facts
        )
        relations = list(
            session.scalars(select(FactRelation).where(FactRelation.input_id == job["input_id"]))
        )
        assert any(item.relation_kind == "python_call" for item in relations)
        assert any(item.relation_kind == "sql_table_reference" for item in relations)
        ambiguous_route = next(
            item
            for key, item in facts.items()
            if key.startswith("repo:python-refund-service:python:function:")
            and "ambiguous_route" in key
        )
        lookup_ids = {
            item.id
            for key, item in facts.items()
            if key.startswith("repo:python-refund-service:python:function:") and "lookup" in key
        }
        assert not any(
            item.relation_kind == "python_call"
            and item.from_object_id == ambiguous_route.id
            and item.to_object_id in lookup_ids
            for item in relations
        )
        bound_possible_usages = [
            item
            for item in relations
            if item.relation_kind == "sql_table_reference"
            and item.to_object_id is not None
            and item.certainty == "possible"
            and (item.attributes or {}).get("access_kind") in {"read", "write"}
        ]
        assert {item.attributes["access_kind"] for item in bound_possible_usages} >= {
            "read",
            "write",
        }
    flow_index = client.get(
        f"/api/v1/projects/{project_id}/flows",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]["items"]
    assert not any(
        item["title"] in {"GET /", "GET /cached", "GET /rebound", "GET /module-rebound"}
        for item in flow_index
    )
    route_flow = next(item for item in flow_index if item["title"] == "POST /refunds/{request_no}")
    flow = client.get(
        f"/api/v1/projects/{project_id}/flows/{route_flow['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]
    flow_text = " ".join(
        f"{node['title']} {node.get('summary') or ''}" for node in flow["nodes"]
    )
    for expected in ("post_refund", "request_refund", "find_by_request_no", "save_refund"):
        assert expected in flow_text
    route_node = next(node for node in flow["nodes"] if "post_refund" in node["title"])
    evidence_id = route_node["evidence"][0]["id"]
    evidence = client.get(
        f"/api/v1/projects/{project_id}/evidence/{evidence_id}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert evidence.status_code == 200, evidence.text
    assert evidence.json()["language"] == "python"
    assert "def post_refund" in evidence.json()["content"]

    data_index = client.get(
        f"/api/v1/projects/{project_id}/data-objects",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]["items"]
    refund = next(item for item in data_index if item["qualified_name"] == "business.refund")
    detail = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]
    assert "refund_request_no_uk" in {item["name"] for item in detail["constraints"]}
    assert {item["access_kind"] for item in detail["usages"]} >= {"read", "write"}
    assert {
        item["certainty"]
        for item in detail["usages"]
        if item["access_kind"] in {"read", "write"}
    } == {"possible"}
    assert any(item["id"] == route_flow["id"] for item in detail["related_flows"])

    graph_index_response = client.get(
        f"/api/v1/projects/{project_id}/graphs",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert graph_index_response.status_code == 200, graph_index_response.text
    graph_index = graph_index_response.json()["data"]
    graph_kinds = {item["graph_kind"] for item in graph_index["items"]}
    assert {
        "system_context",
        "control_flow",
        "data_lineage",
        "database_er",
    } <= graph_kinds
    flow_graph_response = client.get(
        f"/api/v1/projects/{project_id}/graphs/control_flow/{route_flow['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert flow_graph_response.status_code == 200, flow_graph_response.text
    flow_graph = flow_graph_response.json()["data"]
    assert flow_graph["roots"]
    assert flow_graph["coverage"]["included_node_count"] == len(flow_graph["nodes"])

    # Simulate a pre-graph publication and prove that detail generation upgrades it safely.
    with SessionLocal() as session:
        session.execute(
            delete(ReadDocument).where(
                ReadDocument.publication_id == overview["publication_id"],
                ReadDocument.document_kind.in_(("graph_index", "graph")),
            )
        )
        session.commit()
    settings = get_settings()
    old_base_url, old_model_name = settings.model_base_url, settings.model_name
    settings.model_base_url = "https://model.invalid/v1"
    settings.model_name = "fixture-model"
    monkeypatch.setattr(
        worker_module,
        "generate_document_understanding",
        lambda *_args, payload, **_kwargs: payload,
    )
    try:
        generated = client.post(
            f"/api/v1/projects/{project_id}/generation-jobs",
            headers={
                "Idempotency-Key": "python-legacy-graph-upgrade",
                "X-Publication-Sequence": str(sequence),
            },
            json={"target_kind": "flow", "target_id": route_flow["id"], "force": True},
        )
        assert generated.status_code == 202, generated.text
        assert worker_module.run_once(worker_id="python-legacy-graph-upgrade") is True
        generated_job = client.get(f"/api/v1/jobs/{generated.json()['id']}").json()
        assert generated_job["status"] == "succeeded", generated_job
        upgraded_graphs = client.get(f"/api/v1/projects/{project_id}/graphs")
        assert upgraded_graphs.status_code == 200, upgraded_graphs.text
        assert upgraded_graphs.json()["data"]["items"]
    finally:
        settings.model_base_url = old_base_url
        settings.model_name = old_model_name
