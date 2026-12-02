from __future__ import annotations

import difflib
import hashlib
import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

from performance_smoke import _fixture_capture, _prepare_in_process_environment


def _configured_project(client: Any, slug: str, name: str, repository: Path) -> int:
    project = client.post("/api/v1/projects", json={"slug": slug, "name": name})
    project.raise_for_status()
    project_id = int(project.json()["id"])
    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "fixture.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "UPDATE_CYCLE_DB",
            "allowed_schemas": ["business"],
        },
    )
    connection.raise_for_status()
    configured = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={
            "name": "refund-service",
            "local_path": str(repository),
            "database_connection_id": connection.json()["id"],
        },
    )
    configured.raise_for_status()
    return project_id


def _analyze(client: Any, project_id: int, key: str, worker_id: str) -> dict[str, Any]:
    from a_system.worker import run_once

    response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": key},
        json={"reason": key},
    )
    response.raise_for_status()
    job_id = int(response.json()["id"])
    if not run_once(worker_id=worker_id):
        raise RuntimeError(f"worker did not claim update-cycle job {job_id}")
    status = client.get(f"/api/v1/jobs/{job_id}")
    status.raise_for_status()
    if status.json()["status"] != "succeeded":
        raise RuntimeError(f"update-cycle job {job_id} failed: {status.text}")
    overview = client.get(f"/api/v1/projects/{project_id}/overview")
    overview.raise_for_status()
    return overview.json()


def _normalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _normalize(item)
            for key, item in sorted(value.items())
            if key != "id"
            and not key.endswith("_id")
            and key not in {"publication_sequence", "repositories"}
        }
    if isinstance(value, list):
        items = [_normalize(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, ensure_ascii=True, sort_keys=True))
    return value


def _semantic_pages(client: Any, project_id: int, sequence: int) -> dict[str, Any]:
    headers = {"X-Publication-Sequence": str(sequence)}
    overview = client.get(f"/api/v1/projects/{project_id}/overview", headers=headers)
    overview.raise_for_status()
    overview_data = overview.json()["data"]
    data_index = client.get(
        f"/api/v1/projects/{project_id}/data-objects?limit=200", headers=headers
    )
    data_index.raise_for_status()
    data_details = []
    for item in data_index.json()["data"]["items"]:
        detail = client.get(
            f"/api/v1/projects/{project_id}/data-objects/{item['id']}", headers=headers
        )
        detail.raise_for_status()
        data_details.append(detail.json()["data"])
    flow_index = client.get(f"/api/v1/projects/{project_id}/flows?limit=200", headers=headers)
    flow_index.raise_for_status()
    flow_details = []
    for item in flow_index.json()["data"]["items"]:
        detail = client.get(
            f"/api/v1/projects/{project_id}/flows/{item['id']}", headers=headers
        )
        detail.raise_for_status()
        flow_details.append(detail.json()["data"])
    return _normalize(
        {
            "overview": {
                key: overview_data.get(key)
                for key in ("analysis_status", "capabilities", "limitations", "statistics")
            },
            "data_objects": data_details,
            "flows": flow_details,
        }
    )


def _assert_same_semantics(updated: dict[str, Any], clean: dict[str, Any]) -> str:
    updated_text = json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True)
    clean_text = json.dumps(clean, ensure_ascii=False, indent=2, sort_keys=True)
    if updated_text != clean_text:
        difference = "\n".join(
            difflib.unified_diff(
                updated_text.splitlines(),
                clean_text.splitlines(),
                fromfile="updated-project",
                tofile="clean-full-project",
                lineterm="",
            )
        )
        raise AssertionError(f"update/full semantic mismatch:\n{difference}")
    return hashlib.sha256(updated_text.encode()).hexdigest()


def main() -> int:
    cycles = int(os.environ.get("A_SYSTEM_UPDATE_CYCLES", "5"))
    if cycles < 1 or cycles > 1000:
        print("A_SYSTEM_UPDATE_CYCLES must be between 1 and 1000", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="a_system_update_cycle_") as temporary_directory:
        workspace = Path(temporary_directory)
        repository = _prepare_in_process_environment(workspace)
        marker = repository / "src/main/java/example/refund/UpdateCycleMarker.java"
        try:
            from a_system import worker
            from a_system.artifacts import ArtifactStore
            from a_system.cleanup import cleanup_project_history
            from a_system.config import get_settings
            from a_system.database import SessionLocal
            from a_system.main import app
            from a_system.models import (
                AnalysisInput,
                AnalysisJob,
                Artifact,
                DbCapture,
                Evidence,
                FactObject,
                FactRelation,
                FactVersion,
                InputFact,
                InputUnderstanding,
                ModelRun,
                Project,
                ProjectState,
                Publication,
                ReadDocument,
                RepositorySnapshot,
                UnderstandingNode,
            )
            from a_system.worker import claim_job
            from fastapi.testclient import TestClient
            from sqlalchemy import func, select

            worker.capture_postgresql_metadata = lambda *_args: _fixture_capture()

            def material_counts(project_id: int, input_id: int) -> dict[str, int]:
                with SessionLocal() as session:
                    counts = {
                        "artifact": session.scalar(
                            select(func.count()).select_from(Artifact).where(
                                Artifact.project_id == project_id
                            )
                        ),
                        "evidence": session.scalar(
                            select(func.count()).select_from(Evidence).where(
                                Evidence.input_id == input_id
                            )
                        ),
                        "fact_object": session.scalar(
                            select(func.count()).select_from(FactObject).where(
                                FactObject.project_id == project_id
                            )
                        ),
                        "fact_version": session.scalar(
                            select(func.count())
                            .select_from(FactVersion)
                            .join(FactObject, FactObject.id == FactVersion.object_id)
                            .where(FactObject.project_id == project_id)
                        ),
                        "input_fact": session.scalar(
                            select(func.count()).select_from(InputFact).where(
                                InputFact.input_id == input_id
                            )
                        ),
                        "fact_relation": session.scalar(
                            select(func.count()).select_from(FactRelation).where(
                                FactRelation.input_id == input_id
                            )
                        ),
                        "repository_snapshot": session.scalar(
                            select(func.count()).select_from(RepositorySnapshot).where(
                                RepositorySnapshot.input_id == input_id
                            )
                        ),
                        "db_capture": session.scalar(
                            select(func.count()).select_from(DbCapture).where(
                                DbCapture.input_id == input_id
                            )
                        ),
                        "understanding_node": session.scalar(
                            select(func.count()).select_from(UnderstandingNode).where(
                                UnderstandingNode.project_id == project_id
                            )
                        ),
                        "input_understanding": session.scalar(
                            select(func.count()).select_from(InputUnderstanding).where(
                                InputUnderstanding.input_id == input_id
                            )
                        ),
                        "model_run": session.scalar(
                            select(func.count()).select_from(ModelRun).where(
                                ModelRun.input_id == input_id
                            )
                        ),
                    }
                return {key: int(value or 0) for key, value in counts.items()}

            with TestClient(app) as client:
                reuse_project = _configured_project(
                    client, "identical-reuse", "Identical Input Reuse", repository
                )
                reuse_first = _analyze(
                    client, reuse_project, "identical-reuse-first", "reuse-worker-a"
                )
                reuse_input_id = int(reuse_first["input_id"])
                reuse_before = material_counts(reuse_project, reuse_input_id)
                reuse_pages_before = _semantic_pages(
                    client, reuse_project, int(reuse_first["publication_sequence"])
                )
                with SessionLocal() as session:
                    analysis_input = session.get(AnalysisInput, reuse_input_id)
                    signature = (
                        analysis_input.config_snapshot.get("analysis_signature")
                        if analysis_input is not None
                        else None
                    )
                    if not isinstance(signature, dict) or not signature.get(
                        "contract_revision"
                    ):
                        raise AssertionError("analysis input omitted its pipeline signature")

                reuse_second = _analyze(
                    client, reuse_project, "identical-reuse-second", "reuse-worker-b"
                )
                if int(reuse_second["input_id"]) != reuse_input_id:
                    raise AssertionError("identical source and metadata produced a new input")
                reuse_pages_after = _semantic_pages(
                    client, reuse_project, int(reuse_second["publication_sequence"])
                )
                reuse_semantic_hash = _assert_same_semantics(
                    reuse_pages_before, reuse_pages_after
                )
                reuse_after = material_counts(reuse_project, reuse_input_id)
                if reuse_after != reuse_before:
                    difference = "\n".join(
                        difflib.unified_diff(
                            json.dumps(reuse_before, indent=2, sort_keys=True).splitlines(),
                            json.dumps(reuse_after, indent=2, sort_keys=True).splitlines(),
                            fromfile="before-identical-reuse",
                            tofile="after-identical-reuse",
                            lineterm="",
                        )
                    )
                    raise AssertionError(f"identical reuse wrote analysis material:\n{difference}")
                with SessionLocal() as session:
                    reused_publication = session.get(
                        Publication, int(reuse_second["publication_id"])
                    )
                    if (
                        reused_publication is None
                        or reused_publication.summary.get("analysis_mode")
                        != "identical_input_reuse"
                    ):
                        raise AssertionError("publication did not record identical-input reuse")
                reuse_changes = client.get(f"/api/v1/projects/{reuse_project}/changes")
                reuse_changes.raise_for_status()
                if reuse_changes.json()["data"]["items"]:
                    raise AssertionError("identical input published deterministic changes")

                updated_project = _configured_project(
                    client, "update-cycle", "Update Cycle", repository
                )
                with SessionLocal.begin() as session:
                    project = session.get(Project, updated_project)
                    if project is None:
                        raise AssertionError("updated project was not stored")
                    project.retention_count = 2
                publication_ids: set[int] = set()
                input_ids: list[int] = []
                pinned_publication_id: int | None = None
                final_overview: dict[str, Any] = {}
                for revision in range(1, cycles + 1):
                    marker.write_text(
                        "package example.refund;\n\n"
                        "final class UpdateCycleMarker {\n"
                        f"    static final int REVISION = {revision};\n"
                        "}\n",
                        encoding="utf-8",
                    )
                    final_overview = _analyze(
                        client,
                        updated_project,
                        f"update-cycle-{revision:04d}",
                        f"cycle-worker-{revision % 2}",
                    )
                    if final_overview["publication_sequence"] != revision:
                        raise AssertionError("publication sequence skipped or repeated")
                    publication_id = int(final_overview["publication_id"])
                    if publication_id in publication_ids:
                        raise AssertionError("a publication was reused for a changed input")
                    publication_ids.add(publication_id)
                    input_ids.append(int(final_overview["input_id"]))
                    if revision == 1:
                        with SessionLocal.begin() as session:
                            pinned = session.get(Publication, publication_id)
                            if pinned is None:
                                raise AssertionError("first publication was not stored")
                            pinned.pinned = True
                        pinned_publication_id = publication_id
                    read = client.get(
                        f"/api/v1/projects/{updated_project}/data-objects",
                        headers={"X-Publication-Sequence": str(revision)},
                    )
                    read.raise_for_status()

                if cycles > 1:
                    stale = client.get(
                        f"/api/v1/projects/{updated_project}/overview",
                        headers={"X-Publication-Sequence": "1"},
                    )
                    if stale.status_code != 409 or stale.json().get("code") != "publication_changed":
                        raise AssertionError("stale publication read was not rejected")

                expected_publications = min(cycles, 3) + (1 if cycles > 3 else 0)
                with SessionLocal() as session:
                    publications = list(
                        session.scalars(
                            select(Publication).where(
                                Publication.project_id == updated_project
                            )
                        )
                    )
                    if len(publications) != expected_publications:
                        raise AssertionError(
                            f"expected {expected_publications} retained publications, "
                            f"found {len(publications)}"
                        )
                    protected_input_ids = {item.input_id for item in publications}
                    if pinned_publication_id not in {item.id for item in publications}:
                        raise AssertionError("pinned publication was pruned")

                settings = get_settings()
                with SessionLocal.begin() as session:
                    orphan_artifact = ArtifactStore(settings.artifact_root).put_bytes(
                        session,
                        project_id=updated_project,
                        artifact_kind="cleanup-scenario-orphan",
                        content=b"unreferenced cleanup scenario artifact\n",
                        media_type="text/plain",
                    )
                    orphan_artifact_id = orphan_artifact.id
                    orphan_artifact_path = settings.artifact_root / orphan_artifact.storage_key
                if not orphan_artifact_path.is_file():
                    raise AssertionError("cleanup scenario artifact was not stored")

                cleanup_barrier = Barrier(2)

                def read_current_while_cleanup_runs() -> int:
                    cleanup_barrier.wait()
                    reads = 0
                    for _ in range(50):
                        with SessionLocal() as read_session:
                            state = read_session.get(ProjectState, updated_project)
                            if (
                                state is None
                                or state.current_publication_id
                                != int(final_overview["publication_id"])
                            ):
                                raise AssertionError(
                                    "cleanup reader observed a different current publication"
                                )
                            documents = read_session.scalar(
                                select(func.count())
                                .select_from(ReadDocument)
                                .where(
                                    ReadDocument.publication_id
                                    == state.current_publication_id
                                )
                            )
                            if not documents:
                                raise AssertionError(
                                    "cleanup reader observed missing current documents"
                                )
                        reads += 1
                    return reads

                def run_cleanup():  # type: ignore[no-untyped-def]
                    cleanup_barrier.wait()
                    return cleanup_project_history(
                        project_id=updated_project,
                        artifact_root=settings.artifact_root,
                    )

                with ThreadPoolExecutor(max_workers=2) as executor:
                    read_future = executor.submit(read_current_while_cleanup_runs)
                    cleanup_future = executor.submit(run_cleanup)
                    concurrent_cleanup_reads = read_future.result()
                    cleanup = cleanup_future.result()
                if cleanup.skipped_reason is not None:
                    raise AssertionError(f"history cleanup skipped: {cleanup.skipped_reason}")
                expected_deleted_inputs = cycles - len(protected_input_ids)
                if cleanup.deleted_inputs != expected_deleted_inputs:
                    raise AssertionError(
                        f"expected {expected_deleted_inputs} deleted inputs, "
                        f"found {cleanup.deleted_inputs}; blocked={cleanup.blocked_input_ids}"
                    )
                if cleanup.file_failures:
                    raise AssertionError(f"artifact file cleanup failed: {cleanup.file_failures}")
                if cleanup.deleted_artifact_rows == 0 or cleanup.deleted_files == 0:
                    raise AssertionError("unreferenced artifact was not fully deleted")

                with SessionLocal() as session:
                    remaining_inputs = set(
                        session.scalars(
                            select(AnalysisInput.id).where(
                                AnalysisInput.project_id == updated_project
                            )
                        )
                    )
                    if not protected_input_ids <= remaining_inputs:
                        raise AssertionError("cleanup removed a retained publication input")
                    if (set(input_ids) - protected_input_ids) & remaining_inputs:
                        raise AssertionError("cleanup retained an obsolete unblocked input")
                    pinned_documents = session.scalar(
                        select(func.count())
                        .select_from(ReadDocument)
                        .where(ReadDocument.publication_id == pinned_publication_id)
                    )
                    if not pinned_documents:
                        raise AssertionError("cleanup removed pinned publication documents")
                    if session.get(Artifact, orphan_artifact_id) is not None:
                        raise AssertionError("cleanup retained an unreferenced artifact row")
                    if orphan_artifact_path.exists():
                        raise AssertionError("cleanup retained an unreferenced artifact file")

                clean_project = _configured_project(
                    client, "clean-full", "Clean Full", repository
                )
                clean_overview = _analyze(
                    client, clean_project, "clean-full-final", "clean-full-worker"
                )
                updated_pages = _semantic_pages(
                    client, updated_project, int(final_overview["publication_sequence"])
                )
                clean_pages = _semantic_pages(
                    client, clean_project, int(clean_overview["publication_sequence"])
                )
                semantic_hash = _assert_same_semantics(updated_pages, clean_pages)

                active = client.post(
                    f"/api/v1/projects/{clean_project}/analyses",
                    headers={"Idempotency-Key": "cleanup-active-project"},
                    json={"reason": "cleanup must skip active projects"},
                )
                active.raise_for_status()
                with SessionLocal() as session:
                    claimed = claim_job(session, get_settings(), "cleanup-active-worker")
                    if claimed is None or claimed.id != active.json()["id"]:
                        raise AssertionError("active cleanup guard job was not claimed")
                    clean_artifacts_before = session.scalar(
                        select(func.count()).select_from(Artifact).where(
                            Artifact.project_id == clean_project
                        )
                    )
                active_cleanup = cleanup_project_history(
                    project_id=clean_project,
                    artifact_root=get_settings().artifact_root,
                )
                if active_cleanup.skipped_reason != "active_jobs":
                    raise AssertionError("cleanup did not skip a project with a running job")

                with SessionLocal.begin() as session:
                    running = session.get(AnalysisJob, active.json()["id"])
                    if running is None or running.status != "running":
                        raise AssertionError("cleanup changed the running job")
                    clean_artifacts_after = session.scalar(
                        select(func.count()).select_from(Artifact).where(
                            Artifact.project_id == clean_project
                        )
                    )
                    if clean_artifacts_after != clean_artifacts_before:
                        raise AssertionError("cleanup removed active project artifacts")
                    running.status = "cancelled"
                    running.lease_owner = None
                    running.lease_until = None

                with SessionLocal() as session:
                    active_jobs = session.scalar(
                        select(func.count()).select_from(AnalysisJob).where(
                            AnalysisJob.project_id.in_(
                                (reuse_project, updated_project, clean_project)
                            ),
                            AnalysisJob.status.in_(("queued", "running")),
                        )
                    )
                if active_jobs != 0:
                    raise AssertionError(f"found {active_jobs} jobs still queued or running")
        finally:
            from a_system.database import engine

            engine.dispose()

    print(
        json.dumps(
            {
                "cycles": cycles,
                "retained_publications": expected_publications,
                "deleted_inputs": cleanup.deleted_inputs,
                "deleted_artifacts": cleanup.deleted_artifact_rows,
                "deleted_artifact_files": cleanup.deleted_files,
                "active_project_cleanup_skipped": True,
                "concurrent_cleanup_reads": concurrent_cleanup_reads,
                "active_jobs": 0,
                "stale_read_rejected": cycles > 1,
                "identical_input_reused": True,
                "reuse_material_rows_unchanged": True,
                "reuse_semantic_sha256": reuse_semantic_hash,
                "update_full_semantics_equal": True,
                "semantic_sha256": semantic_hash,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
