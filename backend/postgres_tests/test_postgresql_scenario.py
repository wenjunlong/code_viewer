from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import event, func, select
from sqlalchemy.engine import make_url

from a_system import worker as worker_module
from a_system.config import get_settings
from a_system.database import SessionLocal, engine
from a_system.main import app
from a_system.models import (
    AnalysisJob,
    DbCapture,
    Evidence,
    FactObject,
    ProjectState,
    Publication,
    ReadDocument,
    RepositorySnapshot,
    StagedDocument,
)
from a_system.publishing import publish
from a_system.worker import claim_job, run_once

pytestmark = pytest.mark.skipif(
    "A_SYSTEM_TEST_DATABASE_URL" not in os.environ,
    reason="requires the dedicated PostgreSQL acceptance database",
)

READER_USER = "a_system_catalog_reader"
READER_PASSWORD = "catalog-reader-acceptance-only"


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _prepare_repository(root: Path) -> Path:
    source = Path(__file__).resolve().parents[2] / "fixtures" / "java-spring-mybatis"
    repository = root / "refund-service"
    shutil.copytree(source, repository)
    _git(repository, "init", "-b", "main")
    _git(repository, "config", "user.name", "PostgreSQL Acceptance")
    _git(repository, "config", "user.email", "postgres-acceptance@example.invalid")
    _git(repository, "add", ".")
    _git(repository, "commit", "-m", "fixture baseline")
    marker = repository / "src/main/java/example/refund/ScenarioMarker.java"
    marker.write_text(
        "package example.refund;\npublic final class ScenarioMarker {}\n",
        encoding="utf-8",
    )
    return repository


def _install_database_fixture() -> None:
    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    fixture_root = Path(__file__).resolve().parents[2] / "fixtures" / "postgres"
    fixture = (fixture_root / "01-schema-v1.sql").read_text(encoding="utf-8")
    reader_role = (fixture_root / "00-create-role.sql").read_text(encoding="utf-8")
    with psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=url.username,
        password=url.password,
    ) as connection:
        role_exists = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)",
            (READER_USER,),
        ).fetchone()[0]
        if role_exists:
            connection.execute(
                sql.SQL("DROP OWNED BY {}").format(sql.Identifier(READER_USER))
            )
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(READER_USER)))
        connection.execute("DROP SCHEMA IF EXISTS business CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS reporting CASCADE")
        connection.execute(fixture, prepare=False)
        connection.execute(reader_role, prepare=False)
    os.environ["A_SYSTEM_SECRET_SCENARIO_DB"] = json.dumps(
        {"username": READER_USER, "password": READER_PASSWORD}
    )


def _assert_reader_cannot_read_business_rows() -> None:
    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    with psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=READER_USER,
        password=READER_PASSWORD,
        application_name="a-system-permission-probe",
        autocommit=True,
    ) as connection:
        privileges = connection.execute(
            "SELECT current_user, has_table_privilege(current_user, "
            "'business.refund', 'SELECT')"
        ).fetchone()
        assert privileges == (READER_USER, False)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT * FROM business.refund").fetchall()


def _execute_database_sql(script: str) -> None:
    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    with psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=url.username,
        password=url.password,
    ) as connection:
        connection.execute(script, prepare=False)


def _reader_can_execute_validation_function() -> bool:
    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    with psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=READER_USER,
        password=READER_PASSWORD,
        application_name="a-system-function-permission-probe",
    ) as connection:
        return bool(
            connection.execute(
                "SELECT has_function_privilege("
                "current_user, 'business.validate_refund_status()', 'EXECUTE')"
            ).fetchone()[0]
        )


def _assert_database_constraints(project_id: int, slug: str) -> None:
    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    with psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=url.username,
        password=url.password,
        autocommit=True,
    ) as connection:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            connection.execute(
                "INSERT INTO meta.project_state (project_id) VALUES (%s)",
                (project_id + 1_000_000,),
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            connection.execute(
                "INSERT INTO meta.project "
                "(slug, name, default_view, retention_count, config_revision) "
                "VALUES (%s, %s, 'data', 20, 1)",
                (slug, "duplicate slug must fail"),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "UPDATE meta.project SET retention_count = 0 WHERE id = %s",
                (project_id,),
            )


def _create_project(client: TestClient, slug: str, repository: Path) -> tuple[int, int]:
    project_response = client.post(
        "/api/v1/projects", json={"slug": slug, "name": f"Scenario {slug}"}
    )
    assert project_response.status_code == 201, project_response.text
    project_id = project_response.json()["id"]

    url = make_url(os.environ["A_SYSTEM_TEST_DATABASE_URL"])
    connection_response = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "scenario-db",
            "host": os.environ.get("A_SYSTEM_TEST_DATABASE_HOST", url.host),
            "port": url.port or 5432,
            "database_name": url.database,
            "environment": "acceptance",
            "credential_ref": "SCENARIO_DB",
            "allowed_schemas": ["business"],
        },
    )
    assert connection_response.status_code == 201, connection_response.text
    connection_id = connection_response.json()["id"]
    repository_response = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={
            "name": "refund-service",
            "local_path": str(repository),
            "database_connection_id": connection_id,
            "exclude_globs": ["target/**"],
        },
    )
    assert repository_response.status_code == 201, repository_response.text
    test_response = client.post(
        f"/api/v1/projects/{project_id}/database-connections/{connection_id}/test"
    )
    assert test_response.status_code == 200, test_response.text
    assert test_response.json()["authenticated"] is True
    return project_id, connection_id


def _queue_analysis(client: TestClient, project_id: int, key: str) -> int:
    response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": key},
        json={"reason": "PostgreSQL scenario acceptance"},
    )
    assert response.status_code == 202, response.text
    retry = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": key},
        json={"reason": "Client retry must be idempotent"},
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["id"] == response.json()["id"]
    return response.json()["id"]


def _claim(worker_id: str, barrier: threading.Barrier) -> int | None:
    barrier.wait(timeout=10)
    with SessionLocal() as session:
        job = claim_job(session, get_settings(), worker_id)
        return job.id if job is not None else None


def _run_worker(worker_id: str, barrier: threading.Barrier) -> bool:
    barrier.wait(timeout=10)
    return run_once(worker_id=worker_id)


def _change_repository(repository: Path, marker: str) -> None:
    path = repository / "src/main/java/example/refund/ScenarioMarker.java"
    path.write_text(
        "package example.refund;\n"
        f"// {marker}\n"
        "public final class ScenarioMarker {}\n",
        encoding="utf-8",
    )


def _current_publication(project_id: int) -> tuple[int, int]:
    with SessionLocal() as session:
        state = session.get(ProjectState, project_id)
        assert state is not None and state.current_publication_id is not None
        count = session.scalar(
            select(func.count())
            .select_from(Publication)
            .where(Publication.project_id == project_id)
        )
        return state.current_publication_id, int(count or 0)


def _claim_then_exit(worker_id: str) -> subprocess.CompletedProcess[str]:
    script = """
import os
from a_system.config import get_settings
from a_system.database import SessionLocal
from a_system.worker import claim_job
with SessionLocal() as session:
    job = claim_job(session, get_settings(), os.environ['A_SYSTEM_CRASH_WORKER_ID'])
    if job is None:
        raise SystemExit(2)
os._exit(23)
"""
    environment = {**os.environ, "A_SYSTEM_CRASH_WORKER_ID": worker_id}
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_postgresql_migrations_workers_capture_and_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_database_fixture()
    _assert_reader_cannot_read_business_rows()
    settings = get_settings()
    repository = _prepare_repository(settings.artifact_root.parent)

    with TestClient(app) as client:
        first_project_id, _ = _create_project(client, "postgres-scenario-a", repository)
        _assert_database_constraints(first_project_id, "postgres-scenario-a")

        revision_barrier = threading.Barrier(2)

        def patch_project(name: str):  # type: ignore[no-untyped-def]
            revision_barrier.wait()
            return client.patch(
                f"/api/v1/projects/{first_project_id}",
                headers={"If-Match": '"1"'},
                json={"name": name},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            revisions = list(executor.map(patch_project, ("Revision A", "Revision B")))
        assert sorted(response.status_code for response in revisions) == [200, 412]

        request_barrier = threading.Barrier(2)

        def queue_same_key(_index: int):  # type: ignore[no-untyped-def]
            request_barrier.wait()
            return client.post(
                f"/api/v1/projects/{first_project_id}/analyses",
                headers={"Idempotency-Key": "postgres-scenario-job-a"},
                json={"reason": "concurrent idempotent acceptance"},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            requests = list(executor.map(queue_same_key, range(2)))
        assert all(response.status_code == 202 for response in requests)
        assert len({response.json()["id"] for response in requests}) == 1
        first_job_id = requests[0].json()["id"]

        claim_barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_claim, worker_id, claim_barrier)
                for worker_id in ("claim-worker-a", "claim-worker-b")
            ]
            claims = [future.result() for future in futures]
        assert claims.count(first_job_id) == 1
        assert claims.count(None) == 1

        with SessionLocal.begin() as session:
            claimed = session.get(AnalysisJob, first_job_id)
            assert claimed is not None
            first_owner = claimed.lease_owner
            claimed.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        with SessionLocal() as session:
            takeover = claim_job(session, settings, "takeover-worker")
            assert takeover is not None
            assert takeover.id == first_job_id
            assert takeover.lease_owner != first_owner
            assert takeover.attempt == 2
        with SessionLocal.begin() as session:
            reset = session.get(AnalysisJob, first_job_id)
            assert reset is not None
            reset.status = "queued"
            reset.lease_owner = None
            reset.lease_until = None

        second_project_id, _ = _create_project(client, "postgres-scenario-b", repository)
        second_job_id = _queue_analysis(client, second_project_id, "postgres-scenario-job-b")

        worker_barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda worker_id: _run_worker(worker_id, worker_barrier),
                    ("scenario-worker-a", "scenario-worker-b"),
                )
            )
        assert results == [True, True]

        # A claiming process exits without cleanup; another worker recovers after lease expiry.
        first_current_id, first_publication_count = _current_publication(first_project_id)
        _change_repository(repository, "worker process exit recovery")
        recovery_job_id = _queue_analysis(
            client, first_project_id, "postgres-scenario-worker-exit"
        )
        crashed = _claim_then_exit("crashed-worker-process")
        assert crashed.returncode == 23, crashed.stdout + crashed.stderr
        with SessionLocal.begin() as session:
            crashed_job = session.get(AnalysisJob, recovery_job_id)
            assert crashed_job is not None
            assert crashed_job.status == "running"
            assert crashed_job.lease_owner == "crashed-worker-process"
            crashed_job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        assert run_once(worker_id="recovery-worker") is True
        recovered = client.get(f"/api/v1/jobs/{recovery_job_id}").json()
        assert recovered["status"] == "succeeded", recovered
        recovered_current_id, recovered_count = _current_publication(first_project_id)
        assert recovered_current_id != first_current_id
        assert recovered_count == first_publication_count + 1

        # Raising after publication writes proves the real PostgreSQL transaction rolls back fully.
        _change_repository(repository, "publication transaction rollback")
        rollback_job_id = _queue_analysis(
            client, first_project_id, "postgres-scenario-publish-rollback"
        )
        before_rollback_id, before_rollback_count = _current_publication(first_project_id)
        real_publish = worker_module.publish

        def fail_during_document_insert(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: object,
        ) -> None:
            normalized = " ".join(statement.casefold().split())
            if "insert into read_ui.document" in normalized:
                raise RuntimeError("injected PostgreSQL failure before publication commit")

        event.listen(engine, "before_cursor_execute", fail_during_document_insert)
        try:
            assert run_once(worker_id="rollback-worker") is True
        finally:
            event.remove(engine, "before_cursor_execute", fail_during_document_insert)
        rollback_status = client.get(f"/api/v1/jobs/{rollback_job_id}").json()
        assert rollback_status["status"] == "failed", rollback_status
        assert _current_publication(first_project_id) == (
            before_rollback_id,
            before_rollback_count,
        )
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count())
                .select_from(Publication)
                .where(Publication.job_id == rollback_job_id)
            ) == 0

        # Cross-project and old-input evidence must make publication fail atomically.
        with SessionLocal() as session:
            foreign_evidence_id = session.scalar(
                select(Evidence.id)
                .join(AnalysisJob, AnalysisJob.input_id == Evidence.input_id)
                .where(AnalysisJob.project_id == second_project_id)
                .limit(1)
            )
            old_input_evidence_id = session.scalar(
                select(Evidence.id)
                .join(AnalysisJob, AnalysisJob.input_id == Evidence.input_id)
                .where(
                    AnalysisJob.project_id == first_project_id,
                    AnalysisJob.id == recovery_job_id,
                )
                .limit(1)
            )
        assert foreign_evidence_id is not None and old_input_evidence_id is not None
        _change_repository(repository, "cross ownership publication rejection")
        ownership_job_id = _queue_analysis(
            client, first_project_id, "postgres-scenario-cross-ownership"
        )
        before_rejection = _current_publication(first_project_id)

        def inject_cross_owned_evidence(*args: object, **kwargs: object) -> Publication:
            session = args[0]
            assert hasattr(session, "scalar")
            job_id = int(kwargs["job_id"])
            staged = session.scalar(
                select(StagedDocument)
                .where(StagedDocument.job_id == job_id)
                .order_by(StagedDocument.document_kind, StagedDocument.document_key)
                .limit(1)
            )
            assert staged is not None
            payload = deepcopy(staged.payload)
            payload["evidence"] = [
                {"id": int(foreign_evidence_id)},
                {"id": int(old_input_evidence_id)},
            ]
            staged.payload = payload
            return real_publish(*args, **kwargs)

        monkeypatch.setattr(worker_module, "publish", inject_cross_owned_evidence)
        assert run_once(worker_id="ownership-worker") is True
        monkeypatch.setattr(worker_module, "publish", real_publish)
        ownership_status = client.get(f"/api/v1/jobs/{ownership_job_id}").json()
        assert ownership_status["status"] == "failed", ownership_status
        assert _current_publication(first_project_id) == before_rejection
        with SessionLocal() as session:
            assert session.scalar(
                select(func.count())
                .select_from(Publication)
                .where(Publication.job_id == ownership_job_id)
            ) == 0

        # V6 removes the function definition permission. Incomplete metadata must
        # fail closed while the last complete publication remains readable.
        fixture_root = Path(__file__).resolve().parents[2] / "fixtures" / "postgres"
        v6_sql = (fixture_root / "versions" / "V6-reduce-permissions.sql").read_text(
            encoding="utf-8"
        )
        assert _reader_can_execute_validation_function() is True
        before_permission_reduction = _current_publication(first_project_id)
        old_overview_response = client.get(
            f"/api/v1/projects/{first_project_id}/overview"
        )
        assert old_overview_response.status_code == 200, old_overview_response.text
        old_overview = old_overview_response.json()
        assert old_overview["publication_id"] == before_permission_reduction[0]

        _execute_database_sql(v6_sql)
        try:
            assert _reader_can_execute_validation_function() is False
            _change_repository(repository, "database definition permission reduced")
            permission_job_id = _queue_analysis(
                client, first_project_id, "postgres-scenario-permission-reduced"
            )
            assert run_once(worker_id="permission-worker") is True
            permission_status = client.get(f"/api/v1/jobs/{permission_job_id}").json()
            assert permission_status["status"] == "failed", permission_status
            assert permission_status["error"]["message"] == (
                "database metadata capture was incomplete; current publication was preserved"
            )
            assert _current_publication(first_project_id) == before_permission_reduction
            preserved_overview = client.get(
                f"/api/v1/projects/{first_project_id}/overview",
                headers={
                    "X-Publication-Sequence": str(old_overview["publication_sequence"]),
                },
            )
            assert preserved_overview.status_code == 200, preserved_overview.text
            assert (
                preserved_overview.json()["publication_id"]
                == old_overview["publication_id"]
            )
        finally:
            _execute_database_sql(
                "GRANT EXECUTE ON FUNCTION business.validate_refund_status() "
                "TO a_system_catalog_reader"
            )
        assert _reader_can_execute_validation_function() is True

    required_documents = {
        ("overview", "main"),
        ("data_index", "main"),
        ("flow_index", "main"),
        ("changes", "main"),
    }
    with SessionLocal() as session:
        original_first_job = session.get(AnalysisJob, first_job_id)
        assert original_first_job is not None and original_first_job.status == "succeeded"
        original_first_publication = session.scalar(
            select(Publication).where(Publication.job_id == first_job_id)
        )
        assert original_first_publication is not None
        assert original_first_publication.status == "superseded"
        jobs = [
            session.get(AnalysisJob, job_id)
            for job_id in (recovery_job_id, second_job_id)
        ]
        assert all(job is not None and job.status == "succeeded" for job in jobs)
        assert session.scalar(select(func.count()).select_from(AnalysisJob)) == 6
        rollback_job = session.get(AnalysisJob, rollback_job_id)
        ownership_job = session.get(AnalysisJob, ownership_job_id)
        permission_job = session.get(AnalysisJob, permission_job_id)
        assert rollback_job is not None and rollback_job.status == "failed"
        assert ownership_job is not None and ownership_job.status == "failed"
        assert permission_job is not None and permission_job.status == "failed"

        for project_id, job in zip((first_project_id, second_project_id), jobs, strict=True):
            assert job is not None and job.input_id is not None
            state = session.get(ProjectState, project_id)
            assert state is not None and state.current_publication_id is not None
            publication = session.get(Publication, state.current_publication_id)
            assert publication is not None
            assert publication.job_id == job.id
            assert publication.input_id == job.input_id
            documents = list(
                session.scalars(
                    select(ReadDocument).where(ReadDocument.publication_id == publication.id)
                )
            )
            document_keys = {(item.document_kind, item.document_key) for item in documents}
            assert required_documents <= document_keys
            assert all(item.project_id == project_id for item in documents)

            snapshot = session.scalar(
                select(RepositorySnapshot).where(RepositorySnapshot.input_id == job.input_id)
            )
            assert snapshot is not None and snapshot.dirty is True
            evidence = list(
                session.scalars(select(Evidence).where(Evidence.input_id == job.input_id))
            )
            assert any(
                item.locator.get("path", "").endswith("ScenarioMarker.java") for item in evidence
            )

            capture = session.scalar(select(DbCapture).where(DbCapture.input_id == job.input_id))
            assert capture is not None and capture.status == "complete"
            scope = capture.completeness["scopes"][0]
            assert scope["counts"]["tables"] >= 2
            assert scope["counts"]["views"] >= 1
            assert scope["counts"]["materialized_views"] >= 1
            assert scope["counts"]["functions"] >= 1
            assert scope["counts"]["triggers"] >= 1
            kinds = set(
                session.scalars(
                    select(FactObject.object_kind).where(FactObject.project_id == project_id)
                )
            )
            assert {
                "db_table",
                "db_view",
                "db_materialized_view",
                "db_function",
                "db_trigger",
            } <= kinds

            before = session.scalar(
                select(func.count()).select_from(Publication).where(Publication.job_id == job.id)
            )
            same_publication = publish(session, job_id=job.id)
            after = session.scalar(
                select(func.count()).select_from(Publication).where(Publication.job_id == job.id)
            )
            assert same_publication.id == publication.id
            assert before == after == 1

    engine.dispose()
