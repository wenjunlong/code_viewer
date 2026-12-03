from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path


def _assert_problem(response, status: int, code: str) -> None:  # type: ignore[no-untyped-def]
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == status
    assert body["code"] == code
    assert body["request_id"]


def _run_worker_once() -> bool:
    from a_system.worker import run_once

    return run_once(worker_id="acceptance-worker")


def test_complete_project_analysis_publish_and_failure_recovery(
    client, source_repository: Path, invalid_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ok"}
    assert client.get("/api/v1/session").json()["role"] == "admin"

    denied = client.post(
        "/api/v1/projects",
        headers={"X-Dev-Role": "reader"},
        json={"slug": "refund-reader", "name": "Denied"},
    )
    _assert_problem(denied, 403, "permission_denied")

    invalid = client.post(
        "/api/v1/projects",
        json={"slug": "INVALID", "name": ""},
    )
    _assert_problem(invalid, 422, "validation_failed")
    unexpected = client.post(
        "/api/v1/projects",
        json={"slug": "unexpected-field", "name": "Unexpected", "nam": "typo"},
    )
    _assert_problem(unexpected, 422, "validation_failed")

    created = client.post(
        "/api/v1/projects",
        json={"slug": "refund-system", "name": "Refund System", "default_view": "data"},
    )
    assert created.status_code == 201, created.text
    project = created.json()
    project_id = project["id"]
    assert project["current_publication_id"] is None

    duplicate = client.post("/api/v1/projects", json={"slug": "refund-system", "name": "Duplicate"})
    _assert_problem(duplicate, 409, "project_slug_exists")

    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={
            "name": "refund-service",
            "local_path": str(source_repository),
            "exclude_globs": ["target/**"],
        },
    )
    assert repository.status_code == 201, repository.text
    assert repository.json()["local_path"] == source_repository.name

    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business-test",
            "host": "db.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "REFUND_TEST_DB",
            "allowed_schemas": ["business"],
        },
    )
    assert connection.status_code == 201, connection.text
    assert "password" not in connection.text.lower()

    from a_system.database_capture import MetadataCapture

    capture = MetadataCapture(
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
                    {"name": "refund_request_no_key", "column_names": ["request_no"]}
                ],
                "check_constraints": [],
                "indexes": [],
            }
        ],
        limitations=[],
    )
    monkeypatch.setattr("a_system.worker.capture_postgresql_metadata", lambda *_args: capture)

    detail = client.get(f"/api/v1/projects/{project_id}")
    assert detail.status_code == 200
    assert detail.headers["etag"] == '"1"'
    for path in (
        f"/api/v1/projects/{project_id}",
        f"/api/v1/projects/{project_id}/repositories/{repository.json()['id']}",
        f"/api/v1/projects/{project_id}/database-connections/{connection.json()['id']}",
    ):
        empty_patch = client.patch(path, headers={"If-Match": '"1"'}, json={})
        _assert_problem(empty_patch, 422, "validation_failed")
    typo_patch = client.patch(
        f"/api/v1/projects/{project_id}",
        headers={"If-Match": '"1"'},
        json={"nam": "typo"},
    )
    _assert_problem(typo_patch, 422, "validation_failed")
    unchanged_detail = client.get(f"/api/v1/projects/{project_id}")
    assert unchanged_detail.headers["etag"] == '"1"'
    assert unchanged_detail.json()["repositories"][0]["config_revision"] == 1
    assert unchanged_detail.json()["database_connections"][0]["config_revision"] == 1
    missing_revision = client.patch(
        f"/api/v1/projects/{project_id}",
        json={"name": "Must Include Revision"},
    )
    _assert_problem(missing_revision, 428, "revision_required")
    updated = client.patch(
        f"/api/v1/projects/{project_id}",
        headers={"If-Match": '"1"'},
        json={"name": "Refund Service"},
    )
    assert updated.status_code == 200
    stale = client.patch(
        f"/api/v1/projects/{project_id}",
        headers={"If-Match": '"1"'},
        json={"name": "Must Not Win"},
    )
    _assert_problem(stale, 412, "revision_changed")

    analysis = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "acceptance-baseline"},
        json={"reason": "acceptance baseline", "generate_core_understanding": True},
    )
    assert analysis.status_code == 202, analysis.text
    job = analysis.json()
    assert job["status"] == "queued"
    same_analysis = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "acceptance-baseline"},
        json={"reason": "client retry"},
    )
    assert same_analysis.json()["id"] == job["id"]
    merged_analysis = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "acceptance-merged-request"},
        json={"reason": "newest queued target", "generate_core_understanding": True},
    )
    assert merged_analysis.json()["id"] == job["id"]

    assert _run_worker_once() is True
    completed = client.get(f"/api/v1/jobs/{job['id']}")
    assert completed.status_code == 200
    assert completed.json()["status"] == "succeeded", completed.text
    assert completed.json()["input_id"] is not None

    from sqlalchemy import select

    from a_system.database import SessionLocal
    from a_system.models import FactObject, FactRelation, FactVersion, InputFact

    annotation_sql_key = (
        "repo:refund-service:mybatis:example.refund.RefundMapper.countByOrderId"
    )
    annotation_method_key = (
        "repo:refund-service:java:method:"
        "example.refund.RefundMapper#countByOrderId(long)"
    )
    with SessionLocal() as session:
        annotation_sql = session.scalar(
            select(FactObject).where(
                FactObject.project_id == project_id,
                FactObject.stable_key == annotation_sql_key,
            )
        )
        annotation_method = session.scalar(
            select(FactObject).where(
                FactObject.project_id == project_id,
                FactObject.stable_key == annotation_method_key,
            )
        )
        assert annotation_sql is not None
        assert annotation_method is not None
        annotation_version = session.scalar(
            select(FactVersion)
            .join(InputFact, InputFact.fact_version_id == FactVersion.id)
            .where(
                InputFact.input_id == completed.json()["input_id"],
                InputFact.object_id == annotation_sql.id,
            )
        )
        assert annotation_version is not None
        assert annotation_version.attributes["statement_kind"] == "select"
        assert annotation_version.attributes["source_path"].endswith("RefundMapper.java")
        assert annotation_version.attributes["table_references"] == [
            {"catalog": None, "schema": "business", "table": "refund"}
        ]
        annotation_declaration = session.scalar(
            select(FactRelation).where(
                FactRelation.input_id == completed.json()["input_id"],
                FactRelation.relation_kind == "declares",
                FactRelation.from_object_id == annotation_method.id,
                FactRelation.to_object_id == annotation_sql.id,
            )
        )
        assert annotation_declaration is not None

    worker_status = client.get("/api/v1/workers")
    assert worker_status.status_code == 200, worker_status.text
    acceptance_worker = next(
        item for item in worker_status.json() if item["worker_id"] == "acceptance-worker"
    )
    assert acceptance_worker["version"]
    assert acceptance_worker["current_job_id"] is None
    assert acceptance_worker["last_heartbeat"]
    assert acceptance_worker["stale"] is False
    denied_worker_status = client.get(
        "/api/v1/workers", headers={"X-Dev-Role": "reader"}
    )
    _assert_problem(denied_worker_status, 403, "permission_denied")
    merged_retry = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "acceptance-merged-request"},
        json={"reason": "retry after completion"},
    )
    assert merged_retry.json()["id"] == job["id"]

    published_project = client.get(f"/api/v1/projects/{project_id}").json()
    publication_id = published_project["current_publication_id"]
    assert publication_id is not None
    cross_operation_key = client.post(
        f"/api/v1/projects/{project_id}/generation-jobs",
        headers={
            "Idempotency-Key": "acceptance-baseline",
            "X-Publication-Sequence": "1",
        },
        json={"target_kind": "data_object", "target_id": 1},
    )
    _assert_problem(cross_operation_key, 409, "idempotency_key_reused")

    overview_response = client.get(f"/api/v1/projects/{project_id}/overview")
    assert overview_response.status_code == 200, overview_response.text
    overview = overview_response.json()
    sequence = overview["publication_sequence"]
    assert overview["publication_id"] == publication_id
    assert overview["data"]["analysis_status"] in {"complete", "partial"}
    assert overview["data"]["limitations"]
    tool_runs = overview["data"]["tool_runs"]
    assert {item["tool"] for item in tool_runs} >= {
        "git",
        "postgresql-metadata",
        "tree-sitter-java",
        "mybatis-xml",
        "sqlglot",
    }
    assert all(
        item["version"]
        and item["input_hash"]
        and item["status"] in {"complete", "partial"}
        and isinstance(item["completed_scopes"], list)
        and isinstance(item["failed_scopes"], list)
        for item in tool_runs
    )

    data_response = client.get(
        f"/api/v1/projects/{project_id}/data-objects",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert data_response.status_code == 200, data_response.text
    data_names = {
        item.get("qualified_name") or item.get("name")
        for item in data_response.json()["data"].get("items", [])
    }
    assert "business.refund" in data_names
    refund = next(
        item
        for item in data_response.json()["data"]["items"]
        if item["qualified_name"] == "business.refund"
    )
    refund_detail = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert refund_detail.status_code == 200
    assert {item["name"] for item in refund_detail.json()["data"]["columns"]} >= {
        "request_no",
        "status",
    }

    flow_response = client.get(
        f"/api/v1/projects/{project_id}/flows",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert flow_response.status_code == 200, flow_response.text
    flow_data = flow_response.json()["data"]
    assert flow_data.get("items"), flow_data
    flow_id = flow_data["items"][0]["id"]
    flow_text = str(flow_data)
    assert "Refund" in flow_text or "refund" in flow_text

    changes_response = client.get(
        f"/api/v1/projects/{project_id}/changes",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert changes_response.status_code == 200
    assert changes_response.json()["data"]["summary"]

    from sqlalchemy import select

    from a_system.database import SessionLocal
    from a_system.models import Evidence

    with SessionLocal() as session:
        evidence = session.scalar(
            select(Evidence)
            .where(Evidence.input_id == completed.json()["input_id"])
            .order_by(Evidence.id)
        )
        assert evidence is not None
        evidence_id = evidence.id
    evidence_response = client.get(
        f"/api/v1/projects/{project_id}/evidence/{evidence_id}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert evidence_response.status_code == 200, evidence_response.text
    assert evidence_response.json()["content"]

    from a_system.config import get_settings
    from a_system.model_client import (
        ExplanationClaim,
        ExplanationResult,
        ModelResponse,
        ModelUsage,
    )

    settings = get_settings()
    settings.model_base_url = "https://model.example.test/v1"
    settings.model_name = "fixture-model"

    def complete_explanation(context, *, unsafe_text: str | None = None):  # type: ignore[no-untyped-def]
        evidence_ids = context["evidence_ids"]
        texts = {
            "input": "输入事实仅限于已引用的分析材料。",
            "output": "输出事实仅限于已引用的分析材料。",
            "responsibility": "request_no 的唯一约束防止重复保存相同请求号。",
            "condition": "证据未确认的条件保持未知。",
            "state": unsafe_text or "证据未确认的状态转换保持未知。",
            "exception": "证据未确认的异常行为保持未知。",
            "issue": "任何缺少证据支持的行为仍是待确认问题。",
        }
        return ExplanationResult(
            title="退款申请",
            summary="保存退款申请、受理标识和最终处理状态。",
            completion_meaning="ACCEPTED 不是最终完成，它表示等待回调；SUCCEEDED 才表示最终完成。",
            claims=[
                ExplanationClaim(
                    kind=kind,
                    text=text,
                    support_level="supported" if kind == "responsibility" else "unknown",
                    evidence_ids=evidence_ids if kind == "responsibility" else [],
                )
                for kind, text in texts.items()
            ],
        )

    class FixtureModelClient:
        def __init__(self, _settings):  # type: ignore[no-untyped-def]
            pass

        def close(self) -> None:
            pass

        def explain(self, context):  # type: ignore[no-untyped-def]
            return ModelResponse(
                complete_explanation(context),
                ModelUsage(120, 40),
                {"fixture": True},
            )

    monkeypatch.setattr("a_system.understanding.OpenAICompatibleModelClient", FixtureModelClient)
    generation = client.post(
        f"/api/v1/projects/{project_id}/generation-jobs",
        headers={
            "Idempotency-Key": "acceptance-generate-refund",
            "X-Publication-Sequence": str(sequence),
        },
        json={"target_kind": "data_object", "target_id": refund["id"]},
    )
    assert generation.status_code == 202, generation.text
    assert _run_worker_once() is True
    generated_job = client.get(f"/api/v1/jobs/{generation.json()['id']}").json()
    assert generated_job["status"] == "succeeded", generated_job
    generation_retry = client.post(
        f"/api/v1/projects/{project_id}/generation-jobs",
        headers={
            "Idempotency-Key": "acceptance-generate-refund",
            "X-Publication-Sequence": str(sequence + 999),
        },
        json={"target_kind": "data_object", "target_id": refund["id"]},
    )
    assert generation_retry.status_code == 202, generation_retry.text
    assert generation_retry.json()["id"] == generation.json()["id"]
    generated_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    sequence = generated_overview["publication_sequence"]
    publication_id = generated_overview["publication_id"]
    explained = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]
    assert explained["understanding_status"] == "valid"
    assert explained["summary"].startswith("保存退款申请")
    generated_index = client.get(
        f"/api/v1/projects/{project_id}/data-objects",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]["items"]
    generated_summary = next(item for item in generated_index if item["id"] == refund["id"])
    assert generated_summary["understanding_status"] == "valid"
    assert generated_summary["summary"].startswith("保存退款申请")

    from a_system.models import (
        AnalysisJob,
        ModelRun,
        Publication,
        ResultDependency,
        UnderstandingVersion,
    )

    with SessionLocal() as session:
        assert session.query(ModelRun).count() == 1
        assert session.query(UnderstandingVersion).count() == 1
        assert session.query(ResultDependency).count() >= 1

    class MissingSectionsModelClient(FixtureModelClient):
        def explain(self, context):  # type: ignore[no-untyped-def]
            evidence_id = context["evidence_ids"][0]
            result = ExplanationResult(
                title="incomplete",
                summary="Only one semantic section was returned.",
                claims=[
                    ExplanationClaim(
                        kind="responsibility",
                        text="A narrow responsibility claim.",
                        support_level="supported",
                        evidence_ids=[evidence_id],
                    )
                ],
            )
            return ModelResponse(result, ModelUsage(10, 5), {"fixture": "incomplete"})

    class UnsafeJoinModelClient(FixtureModelClient):
        def explain(self, context):  # type: ignore[no-untyped-def]
            return ModelResponse(
                complete_explanation(context, unsafe_text="错误地声称 SQL JOIN is a foreign key。"),
                ModelUsage(10, 5),
                {"fixture": "unsafe-join"},
            )

    class UnsafeCompletionModelClient(FixtureModelClient):
        def explain(self, context):  # type: ignore[no-untyped-def]
            return ModelResponse(
                complete_explanation(
                    context, unsafe_text="错误地声称 ACCEPTED means final success。"
                ),
                ModelUsage(10, 5),
                {"fixture": "unsafe-completion"},
            )

    invalid_model_scenarios = (
        ("missing-sections", MissingSectionsModelClient, "data_object", refund["id"]),
        ("join-as-foreign-key", UnsafeJoinModelClient, "data_object", refund["id"]),
        ("accepted-as-final", UnsafeCompletionModelClient, "flow", flow_id),
    )
    for key, invalid_client, target_kind, target_id in invalid_model_scenarios:
        monkeypatch.setattr("a_system.understanding.OpenAICompatibleModelClient", invalid_client)
        rejected = client.post(
            f"/api/v1/projects/{project_id}/generation-jobs",
            headers={
                "Idempotency-Key": f"acceptance-reject-model-{key}",
                "X-Publication-Sequence": str(sequence),
            },
            json={"target_kind": target_kind, "target_id": target_id, "force": True},
        )
        assert rejected.status_code == 202, rejected.text
        assert _run_worker_once() is True
        rejected_job = client.get(f"/api/v1/jobs/{rejected.json()['id']}").json()
        assert rejected_job["status"] == "failed", rejected_job
        unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert unchanged["publication_id"] == publication_id
        assert unchanged["publication_sequence"] == sequence

    monkeypatch.setattr("a_system.understanding.OpenAICompatibleModelClient", FixtureModelClient)

    late_generation = client.post(
        f"/api/v1/projects/{project_id}/generation-jobs",
        headers={
            "Idempotency-Key": "acceptance-late-model-result",
            "X-Publication-Sequence": str(sequence),
        },
        json={"target_kind": "data_object", "target_id": refund["id"]},
    )
    assert late_generation.status_code == 202, late_generation.text
    late_job_id = late_generation.json()["id"]

    class LateModelClient(FixtureModelClient):
        def explain(self, context):  # type: ignore[no-untyped-def]
            with SessionLocal.begin() as other:
                reclaimed = other.get(AnalysisJob, late_job_id)
                assert reclaimed is not None
                reclaimed.lease_owner = "replacement-model-worker"
                reclaimed.attempt += 1
                reclaimed.lease_until = datetime.now(UTC) + timedelta(minutes=5)
            return super().explain(context)

    monkeypatch.setattr("a_system.understanding.OpenAICompatibleModelClient", LateModelClient)
    assert _run_worker_once() is True
    late_status = client.get(f"/api/v1/jobs/{late_job_id}").json()
    assert late_status["status"] == "running", late_status
    after_late_result = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert after_late_result["publication_id"] == publication_id
    assert after_late_result["publication_sequence"] == sequence
    with SessionLocal.begin() as session:
        assert session.query(Publication).filter_by(job_id=late_job_id).count() == 0
        assert session.query(ModelRun).filter_by(
            job_id=late_job_id, status="discarded"
        ).count() == 1
        reclaimed = session.get(AnalysisJob, late_job_id)
        assert reclaimed is not None
        reclaimed.lease_until = datetime.now(UTC) - timedelta(seconds=1)

    monkeypatch.setattr("a_system.understanding.OpenAICompatibleModelClient", FixtureModelClient)
    assert _run_worker_once() is True
    recovered_model_job = client.get(f"/api/v1/jobs/{late_job_id}").json()
    assert recovered_model_job["status"] == "succeeded", recovered_model_job
    recovered_model_overview = client.get(
        f"/api/v1/projects/{project_id}/overview"
    ).json()
    assert recovered_model_overview["publication_sequence"] == sequence + 1
    sequence = recovered_model_overview["publication_sequence"]
    publication_id = recovered_model_overview["publication_id"]
    with SessionLocal() as session:
        assert session.query(Publication).filter_by(job_id=late_job_id).count() == 1
        assert session.query(ModelRun).filter_by(
            job_id=late_job_id, status="succeeded"
        ).count() == 1

    with SessionLocal() as session:
        model_run_count = session.query(ModelRun).filter_by(
            input_id=recovered_model_job["input_id"]
        ).count()
    original_model_max_tasks = settings.model_max_tasks
    settings.model_max_tasks = model_run_count + 1
    try:
        reserved_generation = client.post(
            f"/api/v1/projects/{project_id}/generation-jobs",
            headers={
                "Idempotency-Key": "acceptance-reserved-model-budget",
                "X-Publication-Sequence": str(sequence),
            },
            json={"target_kind": "data_object", "target_id": refund["id"], "force": True},
        )
        assert reserved_generation.status_code == 202, reserved_generation.text
        exhausted_generation = client.post(
            f"/api/v1/projects/{project_id}/generation-jobs",
            headers={
                "Idempotency-Key": "acceptance-exhausted-model-budget",
                "X-Publication-Sequence": str(sequence),
            },
            json={"target_kind": "flow", "target_id": flow_id, "force": True},
        )
        _assert_problem(exhausted_generation, 409, "model_budget_exhausted")
        cancelled_reservation = client.post(
            f"/api/v1/jobs/{reserved_generation.json()['id']}/cancel"
        )
        assert cancelled_reservation.status_code == 202, cancelled_reservation.text
        assert cancelled_reservation.json()["status"] == "cancelled"
    finally:
        settings.model_max_tasks = original_model_max_tasks

    settings.model_max_input_tokens = 120
    marker = source_repository / "src/main/java/example/refund/ModelRefreshMarker.java"
    try:
        marker.write_text(
            "package example.refund;\nfinal class ModelRefreshMarker {}\n",
            encoding="utf-8",
        )
        refreshed = client.post(
            f"/api/v1/projects/{project_id}/analyses",
            headers={"Idempotency-Key": "acceptance-core-explanations"},
            json={"reason": "generate core explanations", "generate_core_understanding": True},
        )
        assert refreshed.status_code == 202, refreshed.text
        assert _run_worker_once() is True
        refreshed_job = client.get(f"/api/v1/jobs/{refreshed.json()['id']}").json()
        assert refreshed_job["status"] == "succeeded", refreshed_job
        refreshed_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert refreshed_overview["publication_sequence"] == sequence + 1
        assert any(
            "输入 Token 预算" in limitation
            for limitation in refreshed_overview["data"]["limitations"]
        )
        sequence = refreshed_overview["publication_sequence"]
        publication_id = refreshed_overview["publication_id"]
        refreshed_detail = client.get(
            f"/api/v1/projects/{project_id}/data-objects/{refund['id']}",
            headers={"X-Publication-Sequence": str(sequence)},
        ).json()["data"]
        representative_flow_id = next(
            layer["target_ids"][0]
            for layer in refreshed_overview["data"]["understanding_map"]["layers"]
            if layer["key"] == "flows"
        )
        refreshed_flow = client.get(
            f"/api/v1/projects/{project_id}/flows/{representative_flow_id}",
            headers={"X-Publication-Sequence": str(sequence)},
        ).json()["data"]
        assert "valid" in {
            refreshed_detail["understanding_status"],
            refreshed_flow["understanding_status"],
        }
        with SessionLocal() as session:
            assert session.query(ModelRun).filter_by(
                input_id=refreshed_job["input_id"]
            ).count() == 1
    finally:
        marker.unlink(missing_ok=True)

    wrong_version = client.get(
        f"/api/v1/projects/{project_id}/flows",
        headers={"X-Publication-Sequence": str(sequence + 100)},
    )
    _assert_problem(wrong_version, 409, "publication_changed")

    broken_repo = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "broken", "local_path": str(invalid_repository)},
    )
    assert broken_repo.status_code == 201, broken_repo.text
    failed_analysis = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "acceptance-broken-repository"},
        json={"reason": "failure must preserve current publication"},
    )
    assert failed_analysis.status_code == 202
    assert _run_worker_once() is True
    failed_job = client.get(f"/api/v1/jobs/{failed_analysis.json()['id']}").json()
    assert failed_job["status"] == "failed"
    assert failed_job["error"]["code"]
    assert str(invalid_repository) not in failed_job["error"]["message"]
    after_failure = client.get(f"/api/v1/projects/{project_id}").json()
    assert after_failure["current_publication_id"] == publication_id
