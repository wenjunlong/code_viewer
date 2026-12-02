from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, select

from a_system.database import SessionLocal
from a_system.database_capture import MetadataCapture
from a_system.models import (
    AnalysisJob,
    FactObject,
    FactRelation,
    FactVersion,
    InputFact,
    ModelRun,
    Publication,
    StagedDocument,
)


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    return completed.stdout.strip()


def _apply_version(repository: Path, version: str, material: Path) -> None:
    relative = material.relative_to(repository)
    _git(repository, "apply", str(relative))
    _git(repository, "add", ".")
    _git(
        repository,
        "-c",
        "user.name=A System Acceptance",
        "-c",
        "user.email=acceptance@example.invalid",
        "commit",
        "-m",
        version,
    )


def _capture(*, unique_constraint: bool, status: str = "complete") -> MetadataCapture:
    complete = status == "complete"
    return MetadataCapture(
        database_version="17.0",
        status=status,
        scopes=[
            {
                "schema": "business",
                "visible": True,
                "complete": complete,
                "counts": {"tables": 2, "views": 0, "objects": 2},
                "failure_reason": None if complete else "insufficient_privilege",
            }
        ],
        objects=[
            {
                "kind": "table",
                "schema": "business",
                "name": "orders",
                "qualified_name": "business.orders",
                "definition_status": "complete" if complete else "partial",
                "columns": [{"name": "id", "type": "BIGINT", "nullable": False}],
                "primary_key": {"name": "orders_pkey", "constrained_columns": ["id"]},
                "foreign_keys": [],
                "unique_constraints": [],
                "check_constraints": [],
                "indexes": [],
            },
            {
                "kind": "table",
                "schema": "business",
                "name": "refund",
                "qualified_name": "business.refund",
                "definition_status": "complete" if complete else "partial",
                "columns": [
                    {"name": "id", "type": "BIGINT", "nullable": False},
                    {"name": "order_id", "type": "BIGINT", "nullable": False},
                    {"name": "request_no", "type": "TEXT", "nullable": False},
                    {"name": "status", "type": "TEXT", "nullable": False},
                ],
                "primary_key": {"name": "refund_pkey", "constrained_columns": ["id"]},
                "foreign_keys": [
                    {
                        "name": "refund_order_fk",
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
            },
        ],
        limitations=[] if complete else ["insufficient_privilege: business"],
    )


def _start_analysis(client: Any, project_id: int, version: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": f"fixture-sequence-{version.lower()}"},
        json={
            "reason": f"fixture {version}",
            "generate_core_understanding": False,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _run(worker_id: str) -> None:
    from a_system.worker import run_once

    assert run_once(worker_id=worker_id) is True


def _relation_set(input_id: int) -> set[tuple[str, str | None, str | None, str, str, str]]:
    with SessionLocal() as session:
        result = set()
        for relation in session.scalars(
            select(FactRelation).where(FactRelation.input_id == input_id)
        ):
            source = session.get(FactObject, relation.from_object_id)
            target = (
                session.get(FactObject, relation.to_object_id)
                if relation.to_object_id is not None
                else None
            )
            assert source is not None
            result.add(
                (
                    source.stable_key,
                    target.stable_key if target is not None else None,
                    relation.unresolved_target,
                    relation.relation_kind,
                    relation.certainty,
                    json.dumps(relation.attributes, ensure_ascii=False, sort_keys=True),
                )
            )
        return result


def _input_version(input_id: int, stable_key_suffix: str) -> FactVersion:
    with SessionLocal() as session:
        row = session.execute(
            select(FactVersion)
            .join(InputFact, InputFact.fact_version_id == FactVersion.id)
            .join(FactObject, FactObject.id == InputFact.object_id)
            .where(
                InputFact.input_id == input_id,
                FactObject.stable_key.endswith(stable_key_suffix),
            )
        ).scalar_one()
        session.expunge(row)
        return row


def _assert_call(
    input_id: int,
    *,
    source_suffix: str,
    target_suffix: str,
    relation_kind: str,
) -> None:
    relations = _relation_set(input_id)
    matches = [
        item
        for item in relations
        if item[0].endswith(source_suffix)
        and item[1] is not None
        and item[1].endswith(target_suffix)
        and item[3] == relation_kind
    ]
    assert len(matches) == 1, (source_suffix, target_suffix, matches)


def test_fixture_versions_v0_through_v8_run_as_one_ordered_scenario(
    client: Any, source_repository: Path, monkeypatch: Any
) -> None:
    from a_system import worker
    from a_system.config import get_settings
    from a_system.model_client import ExplanationClaim, ExplanationResult, ModelResponse, ModelUsage
    from a_system.publishing import publish as real_publish

    fixture_root = Path(__file__).resolve().parents[2] / "fixtures"
    manifest = yaml.safe_load((fixture_root / "versions.yaml").read_text(encoding="utf-8"))
    versions = manifest["versions"]
    assert [item["id"] for item in versions] == [f"V{index}" for index in range(9)]

    repository_path = source_repository.parent / "refund-service-version-sequence"
    shutil.rmtree(repository_path, ignore_errors=True)
    shutil.copytree(fixture_root / "java-spring-mybatis", repository_path)
    _git(repository_path, "init", "-b", "main")
    _git(repository_path, "add", ".")
    _git(
        repository_path,
        "-c",
        "user.name=A System Acceptance",
        "-c",
        "user.email=acceptance@example.invalid",
        "commit",
        "-m",
        "V0",
    )

    created = client.post(
        "/api/v1/projects",
        json={"slug": "fixture-version-sequence", "name": "Fixture Version Sequence"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(repository_path)},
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

    capture_state = {"value": _capture(unique_constraint=True)}
    monkeypatch.setattr(
        worker,
        "capture_postgresql_metadata",
        lambda _connection, _networks: capture_state["value"],
    )

    # V0 establishes the deterministic source/database baseline.
    v0 = _start_analysis(client, project_id, "V0")
    _run("fixture-v0-worker")
    v0_status = client.get(f"/api/v1/jobs/{v0['id']}").json()
    assert v0_status["status"] == "succeeded", v0_status
    v0_relations = _relation_set(v0_status["input_id"])

    # V1 changes only a comment; all deterministic relations remain identical.
    _apply_version(
        repository_path,
        "V1",
        repository_path / versions[1]["material"].removeprefix("java-spring-mybatis/"),
    )
    v1 = _start_analysis(client, project_id, "V1")
    _run("fixture-v1-worker")
    v1_status = client.get(f"/api/v1/jobs/{v1['id']}").json()
    assert v1_status["status"] == "succeeded", v1_status
    assert _relation_set(v1_status["input_id"]) == v0_relations

    # V2 applies the declared database migration and removes the unique constraint.
    v2_sql = (fixture_root / versions[2]["material"]).read_text(encoding="utf-8")
    assert "DROP CONSTRAINT refund_request_no_uk" in v2_sql
    capture_state["value"] = _capture(unique_constraint=False)
    v2 = _start_analysis(client, project_id, "V2")
    _run("fixture-v2-worker")
    v2_status = client.get(f"/api/v1/jobs/{v2['id']}").json()
    assert v2_status["status"] == "succeeded", v2_status
    v2_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    v2_data = client.get(
        f"/api/v1/projects/{project_id}/data-objects",
        headers={"X-Publication-Sequence": str(v2_overview["publication_sequence"])},
    ).json()["data"]["items"]
    refund = next(item for item in v2_data if item["qualified_name"] == "business.refund")
    v2_detail = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(v2_overview["publication_sequence"])},
    ).json()["data"]
    assert "refund_request_no_uk" not in {item["name"] for item in v2_detail["constraints"]}

    # V3 changes only Mapper SQL; its fact and status-column use change together.
    _apply_version(
        repository_path,
        "V3",
        repository_path / versions[3]["material"].removeprefix("java-spring-mybatis/"),
    )
    v3 = _start_analysis(client, project_id, "V3")
    _run("fixture-v3-worker")
    v3_status = client.get(f"/api/v1/jobs/{v3['id']}").json()
    assert v3_status["status"] == "succeeded", v3_status
    mapper_version = _input_version(
        v3_status["input_id"],
        "mybatis:example.refund.RefundMapper.findByRequestNo",
    )
    assert "status != 'FAILED'" in mapper_version.attributes["raw_text"]
    status_column_suffix = "db:business:column:business.refund.status"
    assert any(
        relation[3] == "sql_column_reference"
        and relation[1] is not None
        and relation[1].endswith(status_column_suffix)
        for relation in _relation_set(v3_status["input_id"])
    )

    # V4 adds a third source writer and connects it to the existing update statement.
    _apply_version(
        repository_path,
        "V4",
        repository_path / versions[4]["material"].removeprefix("java-spring-mybatis/"),
    )
    v4 = _start_analysis(client, project_id, "V4")
    _run("fixture-v4-worker")
    v4_status = client.get(f"/api/v1/jobs/{v4['id']}").json()
    assert v4_status["status"] == "succeeded", v4_status
    _assert_call(
        v4_status["input_id"],
        source_suffix="java:method:example.refund.RefundRecoveryWriter#recover(String)",
        target_suffix="mybatis:example.refund.RefundMapper.updateFinalStatus",
        relation_kind="java_sql_call",
    )

    # V5 resolves the overload conservatively by arity and never links the old signature.
    _apply_version(
        repository_path,
        "V5",
        repository_path / versions[5]["material"].removeprefix("java-spring-mybatis/"),
    )
    v5 = _start_analysis(client, project_id, "V5")
    _run("fixture-v5-worker")
    v5_status = client.get(f"/api/v1/jobs/{v5['id']}").json()
    assert v5_status["status"] == "succeeded", v5_status
    _assert_call(
        v5_status["input_id"],
        source_suffix="java:method:example.refund.RefundController#create(RefundRequest)",
        target_suffix=(
            "java:method:example.refund.RefundService#"
            "requestRefund(long,BigDecimal,String)"
        ),
        relation_kind="java_call",
    )
    controller_relations = [
        relation
        for relation in _relation_set(v5_status["input_id"])
        if relation[0].endswith("java:method:example.refund.RefundController#create(RefundRequest)")
        and relation[3] == "java_call"
    ]
    assert not any(
        relation[1] is not None and relation[1].endswith("requestRefund(RefundRequest)")
        for relation in controller_relations
    )
    v5_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    v5_publication_id = v5_overview["publication_id"]
    v5_sequence = v5_overview["publication_sequence"]

    # V6 reduces database visibility. The failed capture cannot replace current V5 data.
    v6_sql = (fixture_root / versions[6]["material"]).read_text(encoding="utf-8")
    assert "REVOKE" in v6_sql
    capture_state["value"] = _capture(unique_constraint=False, status="partial")
    v6 = _start_analysis(client, project_id, "V6")
    _run("fixture-v6-worker")
    v6_status = client.get(f"/api/v1/jobs/{v6['id']}").json()
    assert v6_status["status"] == "failed", v6_status
    assert "incomplete" in v6_status["error"]["message"]
    after_v6 = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert (after_v6["publication_id"], after_v6["publication_sequence"]) == (
        v5_publication_id,
        v5_sequence,
    )

    # V7 reaches staging, then faults before the publication pointer transaction.
    capture_state["value"] = _capture(unique_constraint=False)
    _apply_version(
        repository_path,
        "V7",
        repository_path / versions[7]["material"].removeprefix("java-spring-mybatis/"),
    )
    v7 = _start_analysis(client, project_id, "V7")

    def fail_before_pointer(_session: Any, **_kwargs: Any) -> None:
        raise RuntimeError("fixture V7 publish fault before current pointer")

    monkeypatch.setattr(worker, "publish", fail_before_pointer)
    _run("fixture-v7-worker")
    monkeypatch.setattr(worker, "publish", real_publish)
    v7_status = client.get(f"/api/v1/jobs/{v7['id']}").json()
    assert v7_status["status"] == "failed", v7_status
    after_v7 = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert (after_v7["publication_id"], after_v7["publication_sequence"]) == (
        v5_publication_id,
        v5_sequence,
    )
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(StagedDocument).where(
                StagedDocument.job_id == v7["id"]
            )
        ) > 0
        assert session.scalar(
            select(func.count()).select_from(Publication).where(Publication.job_id == v7["id"])
        ) == 0

    # Queue an explanation against V5 and hold its provider response until V8 is current.
    settings = get_settings()
    monkeypatch.setattr(settings, "model_base_url", "https://fixture-model.invalid/v1")
    monkeypatch.setattr(settings, "model_name", "fixture-late-model")
    old_generation = client.post(
        f"/api/v1/projects/{project_id}/generation-jobs",
        headers={
            "Idempotency-Key": "fixture-v8-old-model",
            "X-Publication-Sequence": str(v5_sequence),
        },
        json={"target_kind": "data_object", "target_id": refund["id"], "force": True},
    )
    assert old_generation.status_code == 202, old_generation.text
    old_job_id = old_generation.json()["id"]
    model_started = threading.Event()
    release_model = threading.Event()

    class BlockingModelClient:
        def __init__(self, _settings: Any) -> None:
            pass

        def explain(self, context: dict[str, Any]) -> ModelResponse:
            model_started.set()
            assert release_model.wait(timeout=20), "V8 did not release the old model response"
            evidence_ids = context["evidence_ids"]
            return ModelResponse(
                ExplanationResult(
                    title="stale V5 explanation",
                    summary="This result must be discarded after V8 publishes.",
                    claims=[
                        ExplanationClaim(
                            kind=kind,
                            text=f"Stale {kind} result.",
                            support_level="supported" if kind == "responsibility" else "unknown",
                            evidence_ids=evidence_ids if kind == "responsibility" else [],
                        )
                        for kind in (
                            "input",
                            "output",
                            "responsibility",
                            "condition",
                            "state",
                            "exception",
                            "issue",
                        )
                    ],
                    limitations=[],
                ),
                ModelUsage(10, 5),
                {"fixture": "late-v5"},
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "a_system.understanding.OpenAICompatibleModelClient",
        BlockingModelClient,
    )
    old_worker_result: list[bool] = []
    old_thread = threading.Thread(
        target=lambda: old_worker_result.append(
            worker.run_once(worker_id="fixture-v8-old-model-worker")
        ),
        daemon=True,
    )
    old_thread.start()
    assert model_started.wait(timeout=20), "old model worker did not reach the provider"

    # Simulate expiry/recovery: the old attempt loses ownership before V7 is retried as V8.
    with SessionLocal.begin() as session:
        old_job = session.get(AnalysisJob, old_job_id)
        assert old_job is not None and old_job.status == "running"
        old_job.status = "failed"
        old_job.error = {"code": "lease_expired", "message": "superseded during V8 retry"}
        old_job.lease_owner = None
        old_job.lease_until = None
        retry = session.get(AnalysisJob, v7["id"])
        assert retry is not None and retry.status == "failed"
        retry.status = "queued"
        retry.error = None
        retry.finished_at = None
        retry.lease_owner = None
        retry.lease_until = None

    _apply_version(
        repository_path,
        "V8",
        repository_path / versions[8]["material"].removeprefix("java-spring-mybatis/"),
    )
    _run("fixture-v8-retry-worker")
    v8_status = client.get(f"/api/v1/jobs/{v7['id']}").json()
    assert v8_status["status"] == "succeeded", v8_status
    v8_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert v8_overview["publication_sequence"] == v5_sequence + 1

    release_model.set()
    old_thread.join(timeout=20)
    assert not old_thread.is_alive(), "old model worker did not finish"
    assert old_worker_result == [True]
    final_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert final_overview["publication_id"] == v8_overview["publication_id"]
    assert final_overview["publication_sequence"] == v8_overview["publication_sequence"]
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(Publication).where(
                Publication.project_id == project_id,
                Publication.sequence > v5_sequence,
            )
        ) == 1
        assert session.scalar(
            select(func.count()).select_from(ModelRun).where(
                ModelRun.job_id == old_job_id,
                ModelRun.status == "discarded",
            )
        ) == 1
