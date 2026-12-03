from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path


def _start_analysis(client, project_id: int, key: str) -> dict:  # type: ignore[no-untyped-def]
    response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": key},
        json={"reason": key},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _run_worker(worker_id: str) -> None:
    from a_system.worker import run_once

    assert run_once(worker_id=worker_id) is True


def test_expired_worker_cannot_publish_over_newer_target(
    client, source_repository: Path
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system.config import get_settings
    from a_system.database import SessionLocal
    from a_system.models import AnalysisJob, Publication
    from a_system.worker import claim_job

    created = client.post(
        "/api/v1/projects",
        json={"slug": "lease-recovery-gate", "name": "Lease Recovery Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    )
    assert repository.status_code == 201, repository.text

    baseline = _start_analysis(client, project_id, "lease-baseline")
    _run_worker("lease-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    baseline_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    baseline_publication = baseline_overview["publication_id"]
    baseline_sequence = baseline_overview["publication_sequence"]

    marker = source_repository / "lease-recovery-marker.txt"
    try:
        marker.write_text("new target\n", encoding="utf-8")
        abandoned = _start_analysis(client, project_id, "lease-abandoned-target")
        with SessionLocal() as session:
            claimed = claim_job(session, get_settings(), "dead-worker")
            assert claimed is not None and claimed.id == abandoned["id"]

        current = _start_analysis(client, project_id, "lease-newer-target")
        with SessionLocal.begin() as session:
            expired = session.get(AnalysisJob, abandoned["id"])
            assert expired is not None
            expired.lease_until = datetime.now(UTC) - timedelta(seconds=1)

        _run_worker("recovery-worker")
        abandoned_status = client.get(f"/api/v1/jobs/{abandoned['id']}").json()
        assert abandoned_status["status"] == "failed", abandoned_status
        after_old = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert after_old["publication_id"] == baseline_publication
        assert after_old["publication_sequence"] == baseline_sequence

        _run_worker("current-worker")
        current_status = client.get(f"/api/v1/jobs/{current['id']}").json()
        assert current_status["status"] == "succeeded", current_status
        final = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert final["publication_sequence"] == baseline_sequence + 1

        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.job_id == abandoned["id"]
                )
            ) == 0
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.project_id == project_id
                )
            ) == 2
            assert session.scalar(
                select(func.count()).select_from(AnalysisJob).where(
                    AnalysisJob.project_id == project_id,
                    AnalysisJob.status.in_(("queued", "running")),
                )
            ) == 0
    finally:
        marker.unlink(missing_ok=True)


def test_read_only_git_worktree_can_publish_a_dirty_snapshot(tmp_path: Path) -> None:
    import os
    import subprocess

    from a_system.snapshots import capture_snapshot

    repository = tmp_path / "readonly-repository"
    repository.mkdir()
    source = repository / "Example.java"
    source.write_text("class Example { int value() { return 1; } }\n", encoding="utf-8")
    environment = os.environ | {
        "GIT_AUTHOR_NAME": "Snapshot Acceptance",
        "GIT_AUTHOR_EMAIL": "snapshot@example.invalid",
        "GIT_COMMITTER_NAME": "Snapshot Acceptance",
        "GIT_COMMITTER_EMAIL": "snapshot@example.invalid",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repository, env=environment, check=True)
    subprocess.run(["git", "add", "."], cwd=repository, env=environment, check=True)
    subprocess.run(
        ["git", "commit", "-m", "baseline"], cwd=repository, env=environment, check=True
    )
    source.write_text("class Example { int value() { return 2; } }\n", encoding="utf-8")

    objects = repository / ".git" / "objects"
    original_modes = {path: path.stat().st_mode for path in (objects, *objects.rglob("*"))}
    object_files_before = sorted(
        path.relative_to(objects).as_posix() for path in objects.rglob("*") if path.is_file()
    )
    try:
        for path in sorted(original_modes, key=lambda item: len(item.parts), reverse=True):
            path.chmod(0o444 if path.is_file() else 0o555)
        snapshot = capture_snapshot(repository)
    finally:
        for path, mode in sorted(original_modes.items(), key=lambda item: len(item[0].parts)):
            path.chmod(mode)

    assert snapshot.dirty is True
    assert dict(snapshot.files)["Example.java"].endswith(b"return 2; } }\n")
    assert sorted(
        path.relative_to(objects).as_posix() for path in objects.rglob("*") if path.is_file()
    ) == object_files_before


def test_reclaimed_job_fences_stale_worker_publication(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system import worker
    from a_system.database import SessionLocal
    from a_system.models import AnalysisJob, Publication
    from a_system.publishing import publish as real_publish

    created = client.post(
        "/api/v1/projects",
        json={"slug": "lease-fence-gate", "name": "Lease Fence Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201
    baseline = _start_analysis(client, project_id, "lease-fence-baseline")
    _run_worker("lease-fence-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    before = client.get(f"/api/v1/projects/{project_id}/overview").json()

    marker = source_repository / "lease-fence-marker.txt"
    marker.write_text("stale worker must not publish\n", encoding="utf-8")
    try:
        stale_job = _start_analysis(client, project_id, "lease-fence-stale-job")

        def reclaim_before_publish(
            session, *, job_id: int, **fence
        ):  # type: ignore[no-untyped-def]
            with SessionLocal.begin() as other:
                reclaimed = other.get(AnalysisJob, job_id)
                assert reclaimed is not None
                reclaimed.lease_owner = "replacement-worker"
                reclaimed.attempt += 1
                reclaimed.lease_until = datetime.now(UTC) + timedelta(minutes=5)
            return real_publish(session, job_id=job_id, **fence)

        monkeypatch.setattr(worker, "publish", reclaim_before_publish)
        _run_worker("stale-worker")
        monkeypatch.setattr(worker, "publish", real_publish)

        stale_status = client.get(f"/api/v1/jobs/{stale_job['id']}").json()
        assert stale_status["status"] == "running", stale_status
        unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert unchanged["publication_id"] == before["publication_id"]
        assert unchanged["publication_sequence"] == before["publication_sequence"]
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.job_id == stale_job["id"]
                )
            ) == 0
            reclaimed = session.get(AnalysisJob, stale_job["id"])
            assert reclaimed is not None
            assert reclaimed.lease_owner == "replacement-worker"
            assert reclaimed.attempt == 2
    finally:
        marker.unlink(missing_ok=True)


def test_repository_network_and_role_boundaries(
    client, source_repository: Path, tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    created = client.post(
        "/api/v1/projects",
        json={"slug": "security-boundary-gate", "name": "Security Boundary Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    outside = tmp_path / "outside-root"
    outside.mkdir()
    escape = source_repository.parent / "escaped-repository"
    escape.symlink_to(outside, target_is_directory=True)
    try:
        escaped = client.post(
            f"/api/v1/projects/{project_id}/repositories",
            json={"name": "escaped", "local_path": str(escape)},
        )
        assert escaped.status_code == 422, escaped.text
        assert escaped.json()["code"] == "repository_path_not_allowed"
    finally:
        escape.unlink(missing_ok=True)

    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "dns-rebinding",
            "host": "database.example.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "SECURITY_GATE_DB",
            "allowed_schemas": ["business"],
        },
    )
    assert connection.status_code == 201, connection.text

    def rebound_addresses(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 5432)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 5432)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", rebound_addresses)
    rejected = client.post(
        f"/api/v1/projects/{project_id}/database-connections/{connection.json()['id']}/test"
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == "database_host_not_allowed"
    assert "SECURITY_GATE_DB" not in rejected.text

    active_job = _start_analysis(client, project_id, "security-reader-hidden-job")
    admin_detail = client.get(f"/api/v1/projects/{project_id}")
    assert admin_detail.json()["analysis_status"]["id"] == active_job["id"]

    reader_headers = {"X-Dev-Role": "reader"}
    reader_detail = client.get(
        f"/api/v1/projects/{project_id}", headers=reader_headers
    )
    assert reader_detail.status_code == 200, reader_detail.text
    assert reader_detail.json()["repositories"] == []
    assert reader_detail.json()["database_connections"] == []
    assert reader_detail.json()["analysis_status"] is None
    assert "SECURITY_GATE_DB" not in reader_detail.text
    assert "database.example.invalid" not in reader_detail.text
    reader_projects = client.get("/api/v1/projects", headers=reader_headers)
    assert reader_projects.status_code == 200, reader_projects.text
    reader_project = next(
        item for item in reader_projects.json()["items"] if item["id"] == project_id
    )
    assert reader_project["analysis_status"] is None
    reader_job = client.get(f"/api/v1/jobs/{active_job['id']}", headers=reader_headers)
    assert reader_job.status_code == 403, reader_job.text
    assert reader_job.json()["code"] == "permission_denied"
    write_attempts = [
        client.patch(
            f"/api/v1/projects/{project_id}",
            headers={**reader_headers, "If-Match": '"1"'},
            json={"name": "Reader Must Not Write"},
        ),
        client.post(
            f"/api/v1/projects/{project_id}/analyses",
            headers={**reader_headers, "Idempotency-Key": "reader-analysis-denied"},
            json={"reason": "denied"},
        ),
        client.post(
            f"/api/v1/projects/{project_id}/database-connections/{connection.json()['id']}/test",
            headers=reader_headers,
        ),
    ]
    for response in write_attempts:
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "permission_denied"
    cancelled = client.post(f"/api/v1/jobs/{active_job['id']}/cancel")
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["status"] == "cancelled"


def test_cancellation_fence_preserves_current_publication(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system import worker
    from a_system.config import get_settings
    from a_system.database import SessionLocal
    from a_system.models import Publication
    from a_system.publishing import publish as real_publish

    created = client.post(
        "/api/v1/projects",
        json={"slug": "cancellation-fence-gate", "name": "Cancellation Fence Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201

    baseline_response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "cancellation-baseline"},
        json={
            "reason": "cancellation-baseline",
            "generate_core_understanding": False,
        },
    )
    assert baseline_response.status_code == 202, baseline_response.text
    baseline = baseline_response.json()
    _run_worker("cancellation-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    before = client.get(f"/api/v1/projects/{project_id}/overview").json()
    with SessionLocal() as session:
        publication_count = session.scalar(
            select(func.count()).select_from(Publication).where(
                Publication.project_id == project_id
            )
        )

    queued = _start_analysis(client, project_id, "cancellation-queued")
    queued_cancel = client.post(f"/api/v1/jobs/{queued['id']}/cancel")
    assert queued_cancel.status_code == 202, queued_cancel.text
    assert queued_cancel.json()["status"] == "cancelled"
    assert queued_cancel.json()["finished_at"] is not None

    marker = source_repository / "cancellation-fence-marker.txt"
    real_analyze = worker.analyze_repository
    real_generate = worker.generate_document_understanding
    try:
        marker.write_text("cancel during deterministic analysis\n", encoding="utf-8")
        running_analysis = _start_analysis(client, project_id, "cancellation-running-analysis")

        def cancel_during_analysis(*args, **kwargs):  # type: ignore[no-untyped-def]
            response = client.post(f"/api/v1/jobs/{running_analysis['id']}/cancel")
            assert response.status_code == 202, response.text
            assert response.json()["cancel_requested"] is True
            return real_analyze(*args, **kwargs)

        monkeypatch.setattr(worker, "analyze_repository", cancel_during_analysis)
        _run_worker("cancellation-analysis-worker")
        analysis_status = client.get(f"/api/v1/jobs/{running_analysis['id']}").json()
        assert analysis_status["status"] == "cancelled", analysis_status
        monkeypatch.setattr(worker, "analyze_repository", real_analyze)

        marker.write_text("cancel at atomic publication fence\n", encoding="utf-8")
        publish_race = _start_analysis(client, project_id, "cancellation-publish-race")

        def cancel_inside_publish(session, *, job_id: int, **fence):  # type: ignore[no-untyped-def]
            response = client.post(f"/api/v1/jobs/{job_id}/cancel")
            assert response.status_code == 202, response.text
            assert response.json()["cancel_requested"] is True
            return real_publish(session, job_id=job_id, **fence)

        monkeypatch.setattr(worker, "publish", cancel_inside_publish)
        _run_worker("cancellation-publish-worker")
        publish_status = client.get(f"/api/v1/jobs/{publish_race['id']}").json()
        assert publish_status["status"] == "cancelled", publish_status
        monkeypatch.setattr(worker, "publish", real_publish)

        flow_index = client.get(f"/api/v1/projects/{project_id}/flows").json()
        target_kind = "flow"
        targets = flow_index["data"]["items"]
        if not targets:
            data_index = client.get(f"/api/v1/projects/{project_id}/data-objects").json()
            target_kind = "data_object"
            targets = data_index["data"]["items"]
        assert targets
        target_id = targets[0]["id"]
        settings = get_settings()
        monkeypatch.setattr(settings, "model_base_url", "https://model.example.invalid/v1")
        monkeypatch.setattr(settings, "model_name", "cancellation-fixture")
        generation = client.post(
            f"/api/v1/projects/{project_id}/generation-jobs",
            headers={
                "Idempotency-Key": "cancellation-running-generation",
                "X-Publication-Sequence": str(before["publication_sequence"]),
            },
            json={"target_kind": target_kind, "target_id": target_id},
        )
        assert generation.status_code == 202, generation.text

        def cancel_after_model_boundary(*_args, **kwargs):  # type: ignore[no-untyped-def]
            response = client.post(f"/api/v1/jobs/{generation.json()['id']}/cancel")
            assert response.status_code == 202, response.text
            assert response.json()["cancel_requested"] is True
            return dict(kwargs["payload"])

        monkeypatch.setattr(
            worker, "generate_document_understanding", cancel_after_model_boundary
        )
        _run_worker("cancellation-generation-worker")
        generation_status = client.get(
            f"/api/v1/jobs/{generation.json()['id']}"
        ).json()
        assert generation_status["status"] == "cancelled", generation_status

        unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert unchanged["publication_id"] == before["publication_id"]
        assert unchanged["publication_sequence"] == before["publication_sequence"]
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.project_id == project_id
                )
            ) == publication_count
            for job_id in (
                queued["id"],
                running_analysis["id"],
                publish_race["id"],
                generation.json()["id"],
            ):
                assert session.scalar(
                    select(func.count()).select_from(Publication).where(
                        Publication.job_id == job_id
                    )
                ) == 0
    finally:
        monkeypatch.setattr(worker, "analyze_repository", real_analyze)
        monkeypatch.setattr(worker, "generate_document_understanding", real_generate)
        monkeypatch.setattr(worker, "publish", real_publish)
        marker.unlink(missing_ok=True)


def test_incomplete_database_capture_never_replaces_current_publication(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system.database import SessionLocal
    from a_system.database_capture import MetadataCapture
    from a_system.errors import AppError
    from a_system.models import Publication

    created = client.post(
        "/api/v1/projects",
        json={"slug": "capture-fail-closed", "name": "Capture Fail Closed"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201
    assert client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "database.example.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "CAPTURE_FAIL_CLOSED_DB",
            "allowed_schemas": ["business"],
        },
    ).status_code == 201

    complete = MetadataCapture(
        database_version="17.0",
        status="complete",
        scopes=[
            {
                "schema": "business",
                "visible": True,
                "complete": True,
                "counts": {"objects": 0},
                "failure_reason": None,
            }
        ],
        objects=[],
        limitations=[],
    )
    capture_attempts = 0

    def transient_then_complete(*_args):  # type: ignore[no-untyped-def]
        nonlocal capture_attempts
        capture_attempts += 1
        if capture_attempts < 3:
            raise AppError(422, "database_capture_failed", "temporary capture failure")
        return complete

    monkeypatch.setattr("a_system.worker.capture_postgresql_metadata", transient_then_complete)
    monkeypatch.setattr("a_system.worker.time.sleep", lambda _seconds: None)
    baseline = _start_analysis(client, project_id, "capture-complete-baseline")
    _run_worker("capture-complete-worker")
    assert capture_attempts == 3
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    current = client.get(f"/api/v1/projects/{project_id}/overview").json()
    current_publication = current["publication_id"]
    current_sequence = current["publication_sequence"]

    marker = source_repository / "capture-fail-closed-marker.txt"
    try:
        for index, status in enumerate(("partial", "changed_during_capture"), start=1):
            marker.write_text(f"capture failure {index}\n", encoding="utf-8")
            incomplete = MetadataCapture(
                database_version="17.0",
                status=status,
                scopes=[
                    {
                        "schema": "business",
                        "visible": True,
                        "complete": False,
                        "counts": {"objects": 0},
                        "failure_reason": status,
                    }
                ],
                objects=[],
                limitations=[status],
            )
            monkeypatch.setattr(
                "a_system.worker.capture_postgresql_metadata",
                lambda *_args, capture=incomplete: capture,
            )
            failed_job = _start_analysis(client, project_id, f"capture-{status}")
            _run_worker(f"capture-{status}-worker")
            failed = client.get(f"/api/v1/jobs/{failed_job['id']}").json()
            assert failed["status"] == "failed", failed
            assert "capture was incomplete" in failed["error"]["message"]
            database_run = next(
                item
                for item in failed["progress"]["tool_runs"]
                if item["tool"] == "postgresql-metadata"
            )
            assert database_run["status"] == "failed"
            assert database_run["version"]
            assert database_run["input_hash"]
            assert database_run["failed_scopes"]
            unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
            assert unchanged["publication_id"] == current_publication
            assert unchanged["publication_sequence"] == current_sequence

        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.project_id == project_id
                )
            ) == 1
    finally:
        marker.unlink(missing_ok=True)


def test_git_and_model_adapter_failures_are_bounded(
    client, source_repository: Path, tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    import json

    import httpx
    import pytest

    from a_system import model_client, snapshots
    from a_system.config import Settings
    from a_system.model_client import ModelOutputError, OpenAICompatibleModelClient

    created = client.post(
        "/api/v1/projects",
        json={"slug": "adapter-failure-gate", "name": "Adapter Failure Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201
    baseline = _start_analysis(client, project_id, "adapter-failure-baseline")
    _run_worker("adapter-failure-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    current = client.get(f"/api/v1/projects/{project_id}/overview").json()

    trees = iter(("tree-a", "tree-b") * 3)
    monkeypatch.setattr(
        snapshots,
        "_write_worktree",
        lambda _repository, **_snapshot_options: next(trees),
    )
    changing = _start_analysis(client, project_id, "adapter-changing-worktree")
    _run_worker("adapter-changing-worktree-worker")
    changing_status = client.get(f"/api/v1/jobs/{changing['id']}").json()
    assert changing_status["status"] == "failed", changing_status
    assert "worktree kept changing" in changing_status["error"]["message"]
    git_run = changing_status["progress"]["tool_runs"][0]
    assert git_run["tool"] == "git"
    assert git_run["status"] == "failed"
    unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
    assert unchanged["publication_id"] == current["publication_id"]

    secret = tmp_path / "model-key"
    secret.write_text("fixture-secret\n", encoding="utf-8")
    settings = Settings(
        model_base_url="https://model.example.test/v1",
        model_api_key_file=secret,
        model_name="fixture-model",
        model_timeout_seconds=10,
    )
    for variable in (
        "ALL_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "all_proxy",
        "http_proxy",
        "https_proxy",
    ):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(model_client.time, "sleep", lambda _seconds: None)
    context = {
        "evidence_ids": [1],
        "required_evidence_ids": [1],
        "evidence": [{"id": 1}],
        "target": {
            "nodes": [
                {
                    "kind": "condition",
                    "order": 1,
                    "title": "(existing != null)",
                },
                {
                    "kind": "data_operation",
                    "order": 2,
                    "title": "FixtureMapper.findByRequestNo",
                    "summary": "MyBatis read statement",
                },
                {
                    "kind": "data_operation",
                    "order": 3,
                    "title": "FixtureMapper.insert",
                    "summary": "MyBatis insert statement",
                },
            ]
        },
    }
    valid_shape_with_forbidden_evidence = {
        "title": "invalid evidence",
        "summary": "The existing lookup findByRequestNo occurs before insert.",
        "completion_meaning": None,
        "claims": [
            {
                "kind": "responsibility",
                "text": "unsupported claim",
                "support_level": "supported",
                "evidence_ids": [999],
            }
        ],
        "limitations": [],
    }

    def response_payload(content: str) -> dict:
        return {
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }

    cases = {
        "timeout": (
            lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=request)),
            3,
            "failed after three attempts",
        ),
        "rate_limit": (
            lambda _request: httpx.Response(429, json={}),
            3,
            "failed after three attempts",
        ),
        "invalid_json": (
            lambda _request: httpx.Response(200, json=response_payload("not-json")),
            1,
            "invalid structured explanation",
        ),
        "forbidden_evidence": (
            lambda _request: httpx.Response(
                200,
                json=response_payload(json.dumps(valid_shape_with_forbidden_evidence)),
            ),
            1,
            "outside the fixed analysis context",
        ),
        "missing_usage": (
            lambda _request: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        **valid_shape_with_forbidden_evidence,
                                        "claims": [
                                            {
                                                **valid_shape_with_forbidden_evidence["claims"][0],
                                                "evidence_ids": [1],
                                            }
                                        ],
                                    }
                                )
                            }
                        }
                    ]
                },
            ),
            1,
            "omitted valid token usage",
        ),
    }
    for name, (handler, expected_calls, expected_error) in cases.items():
        calls = 0

        def counted_handler(request, *, _handler=handler):  # type: ignore[no-untyped-def]
            nonlocal calls
            calls += 1
            return _handler(request)

        provider = OpenAICompatibleModelClient(settings)
        provider.client.close()
        provider.client = httpx.Client(
            transport=httpx.MockTransport(counted_handler),
            base_url=settings.model_base_url,
        )
        try:
            with pytest.raises(ModelOutputError, match=expected_error):
                provider.explain(context)
        finally:
            provider.close()
        assert calls == expected_calls, name

    wrapped_payload = {
        "ExplanationResult": {
            **valid_shape_with_forbidden_evidence,
            "completion_meaning": "The flow records its final outcome.",
            "claims": [
                {
                    **valid_shape_with_forbidden_evidence["claims"][0],
                    "evidence_ids": [1],
                },
                *[
                    {
                        "kind": kind,
                        "text": f"The supplied evidence does not establish {kind} details.",
                        "support_level": "unknown",
                        "evidence_ids": [],
                    }
                    for kind in ("input", "output", "condition", "state", "exception", "issue")
                ],
            ],
        }
    }
    provider = OpenAICompatibleModelClient(settings)
    provider.client.close()
    wrapped_calls = 0

    def wrapped_handler(request):  # type: ignore[no-untyped-def]
        nonlocal wrapped_calls
        wrapped_calls += 1
        request_body = json.loads(request.content)
        prompt_context = json.loads(request_body["messages"][1]["content"])["context"]
        assert prompt_context["required_evidence_ids"] == [1]
        response_format = request_body["response_format"]
        assert response_format["type"] == "json_schema"
        system_prompt = request_body["messages"][0]["content"]
        assert "certainty is certain or declared" in system_prompt
        assert "possible or unknown, use inferred or unknown" in system_prompt
        claim_schema = response_format["json_schema"]["schema"]["$defs"][
            "ExplanationClaim"
        ]
        assert claim_schema["properties"]["evidence_ids"]["items"]["enum"] == [1]
        assert set(claim_schema["required"]) == set(claim_schema["properties"])
        result_schema = response_format["json_schema"]["schema"]
        assert result_schema["properties"]["completion_meaning"]["type"] == "string"
        assert set(result_schema["required"]) == set(result_schema["properties"])

        def contains_default(value):  # type: ignore[no-untyped-def]
            if isinstance(value, dict):
                return "default" in value or any(contains_default(item) for item in value.values())
            if isinstance(value, list):
                return any(contains_default(item) for item in value)
            return False

        assert not contains_default(result_schema)
        payload = wrapped_payload
        if wrapped_calls == 1:
            payload = {
                "ExplanationResult": {
                    **wrapped_payload["ExplanationResult"],
                    "summary": "Incomplete deterministic coverage.",
                    "claims": [
                        {
                            **wrapped_payload["ExplanationResult"]["claims"][0],
                            "support_level": "inferred",
                            "evidence_ids": [],
                        }
                    ],
                }
            }
        return httpx.Response(
            200,
            json=response_payload(json.dumps(payload)),
        )

    provider.client = httpx.Client(
        transport=httpx.MockTransport(wrapped_handler),
        base_url=settings.model_base_url,
    )
    try:
        response = provider.explain({**context, "target_kind": "flow"})
        assert response.result.title == "invalid evidence"
        assert response.usage.input_tokens == 20
        assert response.usage.output_tokens == 10
        assert wrapped_calls == 2
    finally:
        provider.close()


def test_cross_project_staged_evidence_is_rejected_atomically(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system import worker
    from a_system.database import SessionLocal
    from a_system.models import AnalysisInput, Evidence, Publication, StagedDocument
    from a_system.publishing import publish as real_publish
    from a_system.publishing import stage_document

    project_ids: list[int] = []
    for suffix in ("source", "target"):
        created = client.post(
            "/api/v1/projects",
            json={
                "slug": f"cross-project-{suffix}",
                "name": f"Cross Project {suffix.title()}",
            },
        )
        assert created.status_code == 201, created.text
        project_id = created.json()["id"]
        project_ids.append(project_id)
        assert client.post(
            f"/api/v1/projects/{project_id}/repositories",
            json={
                "name": f"refund-service-{suffix}",
                "local_path": str(source_repository),
            },
        ).status_code == 201
        baseline = _start_analysis(client, project_id, f"cross-project-{suffix}-baseline")
        _run_worker(f"cross-project-{suffix}-worker")
        assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"

    source_project_id, target_project_id = project_ids
    with SessionLocal() as session:
        foreign_evidence = session.scalar(
            select(Evidence)
            .join(AnalysisInput, AnalysisInput.id == Evidence.input_id)
            .where(AnalysisInput.project_id == source_project_id)
            .order_by(Evidence.id)
        )
        assert foreign_evidence is not None
        foreign_evidence_id = foreign_evidence.id

    before = client.get(f"/api/v1/projects/{target_project_id}/overview").json()
    marker = source_repository / "cross-project-evidence-marker.txt"
    marker.write_text("foreign evidence must not publish\n", encoding="utf-8")
    try:
        poisoned_job = _start_analysis(
            client, target_project_id, "cross-project-evidence-poison"
        )

        def inject_foreign_evidence(
            session, *, job_id: int, **fence
        ):  # type: ignore[no-untyped-def]
            overview = session.scalar(
                select(StagedDocument).where(
                    StagedDocument.job_id == job_id,
                    StagedDocument.document_kind == "overview",
                    StagedDocument.document_key == "main",
                )
            )
            assert overview is not None
            payload = dict(overview.payload)
            payload["evidence"] = [{"id": foreign_evidence_id}]
            stage_document(
                session,
                job_id=job_id,
                document_kind="overview",
                document_key="main",
                payload=payload,
            )
            return real_publish(session, job_id=job_id, **fence)

        monkeypatch.setattr(worker, "publish", inject_foreign_evidence)
        _run_worker("cross-project-poison-worker")
        monkeypatch.setattr(worker, "publish", real_publish)

        failed = client.get(f"/api/v1/jobs/{poisoned_job['id']}").json()
        assert failed["status"] == "failed", failed
        assert "another analysis input" in failed["error"]["message"]
        unchanged = client.get(f"/api/v1/projects/{target_project_id}/overview").json()
        assert unchanged["publication_id"] == before["publication_id"]
        assert unchanged["publication_sequence"] == before["publication_sequence"]
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.job_id == poisoned_job["id"]
                )
            ) == 0
    finally:
        marker.unlink(missing_ok=True)


def test_incomplete_document_sets_never_replace_current_publication(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import delete, func, select

    from a_system import worker
    from a_system.database import SessionLocal
    from a_system.models import Publication, StagedDocument
    from a_system.publishing import publish as real_publish

    created = client.post(
        "/api/v1/projects",
        json={"slug": "document-completeness-gate", "name": "Document Completeness Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201

    baseline = _start_analysis(client, project_id, "document-completeness-baseline")
    _run_worker("document-completeness-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    before = client.get(f"/api/v1/projects/{project_id}/overview").json()
    with SessionLocal() as session:
        publication_count = session.scalar(
            select(func.count()).select_from(Publication).where(
                Publication.project_id == project_id
            )
        )

    marker = source_repository / "document-completeness-marker.txt"
    try:
        for fault in ("required_main", "indexed_detail", "invalid_schema"):
            marker.write_text(f"{fault}\n", encoding="utf-8")
            job = _start_analysis(client, project_id, f"document-completeness-{fault}")

            def remove_required_document(
                session, *, job_id: int, _fault: str = fault, **fence
            ):  # type: ignore[no-untyped-def]
                if _fault == "required_main":
                    session.execute(
                        delete(StagedDocument).where(
                            StagedDocument.job_id == job_id,
                            StagedDocument.document_kind == "overview",
                            StagedDocument.document_key == "main",
                        )
                    )
                elif _fault == "indexed_detail":
                    data_index = session.scalar(
                        select(StagedDocument).where(
                            StagedDocument.job_id == job_id,
                            StagedDocument.document_kind == "data_index",
                            StagedDocument.document_key == "main",
                        )
                    )
                    assert data_index is not None and data_index.payload["items"]
                    detail_id = data_index.payload["items"][0]["id"]
                    session.execute(
                        delete(StagedDocument).where(
                            StagedDocument.job_id == job_id,
                            StagedDocument.document_kind == "data_object",
                            StagedDocument.document_key == str(detail_id),
                        )
                    )
                else:
                    overview = session.get(StagedDocument, (job_id, "overview", "main"))
                    assert overview is not None
                    overview.payload = {"summary": "missing the required page contract"}
                return real_publish(session, job_id=job_id, **fence)

            monkeypatch.setattr(worker, "publish", remove_required_document)
            _run_worker(f"document-completeness-{fault}-worker")
            monkeypatch.setattr(worker, "publish", real_publish)

            failed = client.get(f"/api/v1/jobs/{job['id']}").json()
            assert failed["status"] == "failed", failed
            unchanged = client.get(f"/api/v1/projects/{project_id}/overview").json()
            assert unchanged["publication_id"] == before["publication_id"]
            assert unchanged["publication_sequence"] == before["publication_sequence"]
            with SessionLocal() as session:
                assert session.scalar(
                    select(func.count()).select_from(Publication).where(
                        Publication.project_id == project_id
                    )
                ) == publication_count
                assert session.scalar(
                    select(func.count()).select_from(Publication).where(
                        Publication.job_id == job["id"]
                    )
                ) == 0
    finally:
        monkeypatch.setattr(worker, "publish", real_publish)
        marker.unlink(missing_ok=True)


def test_staging_crash_retries_same_job_without_duplicate_material(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import func, select

    from a_system import worker
    from a_system.database import SessionLocal
    from a_system.models import (
        AnalysisJob,
        Evidence,
        FactRelation,
        InputFact,
        Publication,
    )
    from a_system.publishing import publish as real_publish

    created = client.post(
        "/api/v1/projects",
        json={"slug": "staging-retry-gate", "name": "Staging Retry Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    ).status_code == 201
    job = _start_analysis(client, project_id, "staging-retry-same-job")

    def crash_after_staging(_session, **_kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("injected crash after staging")

    monkeypatch.setattr(worker, "publish", crash_after_staging)
    _run_worker("staging-crash-worker")
    failed = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert failed["status"] == "failed", failed
    input_id = failed["input_id"]
    assert input_id is not None

    with SessionLocal() as session:
        counts_before = {
            "evidence": session.scalar(
                select(func.count()).select_from(Evidence).where(Evidence.input_id == input_id)
            ),
            "facts": session.scalar(
                select(func.count()).select_from(InputFact).where(InputFact.input_id == input_id)
            ),
            "relations": session.scalar(
                select(func.count())
                .select_from(FactRelation)
                .where(FactRelation.input_id == input_id)
            ),
        }
        assert all(value for value in counts_before.values())

    monkeypatch.setattr(worker, "publish", real_publish)
    with SessionLocal.begin() as session:
        retry = session.get(AnalysisJob, job["id"])
        assert retry is not None
        retry.status = "queued"
        retry.error = None
        retry.finished_at = None
        retry.lease_owner = None
        retry.lease_until = None
    _run_worker("staging-retry-worker")
    recovered = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert recovered["status"] == "succeeded", recovered
    with SessionLocal() as session:
        counts_after = {
            "evidence": session.scalar(
                select(func.count()).select_from(Evidence).where(Evidence.input_id == input_id)
            ),
            "facts": session.scalar(
                select(func.count()).select_from(InputFact).where(InputFact.input_id == input_id)
            ),
            "relations": session.scalar(
                select(func.count())
                .select_from(FactRelation)
                .where(FactRelation.input_id == input_id)
            ),
        }
        assert counts_after == counts_before
        assert session.scalar(
            select(func.count()).select_from(Publication).where(Publication.job_id == job["id"])
        ) == 1


def test_publish_transaction_rollback_and_health_contract(
    client, source_repository: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import event, func, select
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    from a_system import worker
    from a_system.database import SessionLocal, engine
    from a_system.models import Publication
    from a_system.publishing import publish as real_publish

    created = client.post(
        "/api/v1/projects",
        json={"slug": "publish-rollback-gate", "name": "Publish Rollback Gate"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(source_repository)},
    )
    assert repository.status_code == 201, repository.text

    baseline = _start_analysis(client, project_id, "publish-rollback-baseline")
    _run_worker("publish-rollback-baseline-worker")
    assert client.get(f"/api/v1/jobs/{baseline['id']}").json()["status"] == "succeeded"
    baseline_overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    baseline_publication = baseline_overview["publication_id"]
    baseline_sequence = baseline_overview["publication_sequence"]

    marker = source_repository / "publish-rollback-marker.txt"
    marker.write_text("publish transaction fault\n", encoding="utf-8")
    try:
        failing = _start_analysis(client, project_id, "publish-rollback-injected")

        def fail_before_commit(session: Session) -> None:
            if session.info.get("inject_publish_failure"):
                raise RuntimeError("injected publish transaction failure")

        def publish_with_failure(
            session: Session, *, job_id: int, **fence
        ):  # type: ignore[no-untyped-def]
            session.info["inject_publish_failure"] = True
            try:
                return real_publish(session, job_id=job_id, **fence)
            finally:
                session.info.pop("inject_publish_failure", None)

        event.listen(Session, "before_commit", fail_before_commit)
        monkeypatch.setattr(worker, "publish", publish_with_failure)
        try:
            _run_worker("publish-rollback-failure-worker")
        finally:
            event.remove(Session, "before_commit", fail_before_commit)
            monkeypatch.setattr(worker, "publish", real_publish)

        failed = client.get(f"/api/v1/jobs/{failing['id']}").json()
        assert failed["status"] == "failed", failed
        after_failure = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert after_failure["publication_id"] == baseline_publication
        assert after_failure["publication_sequence"] == baseline_sequence
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.project_id == project_id
                )
            ) == 1
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.job_id == failing["id"]
                )
            ) == 0

        retry = _start_analysis(client, project_id, "publish-rollback-retry")
        _run_worker("publish-rollback-retry-worker")
        assert client.get(f"/api/v1/jobs/{retry['id']}").json()["status"] == "succeeded"
        recovered = client.get(f"/api/v1/projects/{project_id}/overview").json()
        assert recovered["publication_sequence"] == baseline_sequence + 1

        marker.write_text("publish acknowledgement lost\n", encoding="utf-8")
        acknowledgement_lost = _start_analysis(
            client, project_id, "publish-commit-acknowledgement-lost"
        )

        def publish_then_lose_ack(
            session: Session, *, job_id: int, **fence
        ):  # type: ignore[no-untyped-def]
            real_publish(session, job_id=job_id, **fence)
            raise RuntimeError("injected commit acknowledgement loss")

        monkeypatch.setattr(worker, "publish", publish_then_lose_ack)
        _run_worker("publish-ack-reconciliation-worker")
        monkeypatch.setattr(worker, "publish", real_publish)
        reconciled = client.get(
            f"/api/v1/jobs/{acknowledgement_lost['id']}"
        ).json()
        assert reconciled["status"] == "succeeded", reconciled
        after_reconciliation = client.get(
            f"/api/v1/projects/{project_id}/overview"
        ).json()
        assert after_reconciliation["publication_sequence"] == baseline_sequence + 2
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count()).select_from(Publication).where(
                    Publication.job_id == acknowledgement_lost["id"]
                )
            ) == 1

        def unavailable_database():  # type: ignore[no-untyped-def]
            raise OperationalError("SELECT 1", {}, RuntimeError("database unavailable"))

        monkeypatch.setattr(engine, "connect", unavailable_database)
        live = client.get("/health/live")
        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["code"] == "database_not_ready"
    finally:
        marker.unlink(missing_ok=True)
