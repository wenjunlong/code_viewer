from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import delete, exists, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .database import SessionLocal
from .models import (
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
    Investigation,
    InvestigationStep,
    ModelRun,
    Project,
    ProjectState,
    Publication,
    UnderstandingNode,
    UnderstandingVersion,
)
from .publishing import prune_publication_history

CLAIM_ADVISORY_LOCK = 1094931537


@dataclass(slots=True)
class CleanupReport:
    project_id: int
    skipped_reason: str | None = None
    pruned_publications: int = 0
    deleted_inputs: int = 0
    blocked_input_ids: list[int] = field(default_factory=list)
    deleted_fact_versions: int = 0
    deleted_fact_objects: int = 0
    deleted_artifact_rows: int = 0
    deleted_files: int = 0
    file_failures: list[str] = field(default_factory=list)


class _CleanupAborted(RuntimeError):
    pass


class _InputProtected(RuntimeError):
    pass


def _active_jobs(session: Session, project_id: int) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(AnalysisJob)
            .where(
                AnalysisJob.project_id == project_id,
                AnalysisJob.status.in_(("queued", "running")),
            )
        )
        or 0
    )


def _delete_orphan_versions(session: Session, project_id: int) -> tuple[int, int]:
    object_ids = select(FactObject.id).where(FactObject.project_id == project_id)
    deleted_facts = session.execute(
        delete(FactVersion).where(
            FactVersion.object_id.in_(object_ids),
            ~exists(select(InputFact.input_id).where(InputFact.fact_version_id == FactVersion.id)),
        )
    ).rowcount

    node_ids = select(UnderstandingNode.id).where(UnderstandingNode.project_id == project_id)
    session.execute(
        delete(UnderstandingVersion).where(
            UnderstandingVersion.node_id.in_(node_ids),
            ~exists(
                select(InputUnderstanding.input_id).where(
                    InputUnderstanding.understanding_version_id == UnderstandingVersion.id
                )
            ),
        )
    )
    session.flush()

    deleted_objects = session.execute(
        delete(FactObject).where(
            FactObject.project_id == project_id,
            ~exists(select(InputFact.input_id).where(InputFact.object_id == FactObject.id)),
            ~exists(select(FactVersion.id).where(FactVersion.object_id == FactObject.id)),
            ~exists(
                select(FactRelation.id).where(
                    or_(
                        FactRelation.from_object_id == FactObject.id,
                        FactRelation.to_object_id == FactObject.id,
                    )
                )
            ),
            ~exists(
                select(UnderstandingNode.id).where(
                    UnderstandingNode.focus_object_id == FactObject.id
                )
            ),
        )
    ).rowcount
    session.execute(
        delete(UnderstandingNode).where(
            UnderstandingNode.project_id == project_id,
            ~exists(
                select(InputUnderstanding.input_id).where(
                    InputUnderstanding.node_id == UnderstandingNode.id
                )
            ),
            ~exists(
                select(UnderstandingVersion.id).where(
                    UnderstandingVersion.node_id == UnderstandingNode.id
                )
            ),
        )
    )
    return int(deleted_facts or 0), int(deleted_objects or 0)


def _delete_input(session: Session, analysis_input: AnalysisInput) -> tuple[int, int]:
    with session.begin_nested():
        session.execute(delete(FactRelation).where(FactRelation.input_id == analysis_input.id))
        session.execute(delete(InputFact).where(InputFact.input_id == analysis_input.id))
        session.execute(
            delete(InputUnderstanding).where(InputUnderstanding.input_id == analysis_input.id)
        )
        deleted_versions, deleted_objects = _delete_orphan_versions(
            session, analysis_input.project_id
        )
        shared_model_run = session.scalar(
            select(
                exists().where(
                    UnderstandingVersion.model_run_id == ModelRun.id,
                    ModelRun.input_id == analysis_input.id,
                )
            )
        )
        if shared_model_run:
            raise _InputProtected
        session.delete(analysis_input)
        session.flush()
    return deleted_versions, deleted_objects


def _delete_unreferenced_artifacts(
    session: Session, project_id: int
) -> tuple[list[str], list[int]]:
    artifacts = list(
        session.scalars(
            select(Artifact).where(
                Artifact.project_id == project_id,
                ~exists(select(Evidence.id).where(Evidence.artifact_id == Artifact.id)),
                ~exists(select(DbCapture.id).where(DbCapture.raw_artifact_id == Artifact.id)),
                ~exists(select(ModelRun.id).where(ModelRun.result_artifact_id == Artifact.id)),
                ~exists(
                    select(Investigation.id).where(Investigation.result_artifact_id == Artifact.id)
                ),
                ~exists(
                    select(InvestigationStep.id).where(
                        InvestigationStep.observation_artifact_id == Artifact.id
                    )
                ),
            )
        )
    )
    deleted_keys: list[str] = []
    blocked_ids: list[int] = []
    for artifact in artifacts:
        try:
            with session.begin_nested():
                result = session.execute(delete(Artifact).where(Artifact.id == artifact.id))
                session.flush()
                if result.rowcount:
                    deleted_keys.append(artifact.storage_key)
        except IntegrityError:
            blocked_ids.append(artifact.id)
    return deleted_keys, blocked_ids


def _delete_artifact_files(root: Path, storage_keys: list[str]) -> tuple[int, list[str]]:
    root = root.resolve()
    deleted = 0
    failures: list[str] = []
    for storage_key in storage_keys:
        relative = Path(storage_key)
        if relative.is_absolute() or ".." in relative.parts:
            failures.append(storage_key)
            continue
        parent = (root / relative).parent.resolve()
        if not parent.is_relative_to(root):
            failures.append(storage_key)
            continue
        target = parent / relative.name
        try:
            if target.is_symlink():
                failures.append(storage_key)
            elif target.exists():
                target.unlink()
                deleted += 1
        except OSError:
            failures.append(storage_key)
    return deleted, failures


def cleanup_project_history(
    *,
    project_id: int,
    artifact_root: Path,
    session_factory=SessionLocal,
) -> CleanupReport:
    report = CleanupReport(project_id=project_id)
    storage_keys: list[str] = []
    try:
        with session_factory.begin() as session:
            if session.bind is not None and session.bind.dialect.name == "postgresql":
                session.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": CLAIM_ADVISORY_LOCK},
                )
            project = session.scalar(
                select(Project).where(Project.id == project_id).with_for_update()
            )
            if project is None:
                raise _CleanupAborted("project_not_found")
            if _active_jobs(session, project_id):
                raise _CleanupAborted("active_jobs")

            report.pruned_publications = prune_publication_history(session, project=project)
            state = session.get(ProjectState, project_id)
            protected_input_ids = set(
                session.scalars(
                    select(Publication.input_id).where(Publication.project_id == project_id)
                )
            )
            protected_input_ids.update(
                session.scalars(
                    select(Investigation.input_id).where(Investigation.project_id == project_id)
                )
            )
            if state is not None and state.target_input_id is not None:
                protected_input_ids.add(state.target_input_id)
            candidates = list(
                session.scalars(
                    select(AnalysisInput)
                    .where(
                        AnalysisInput.project_id == project_id,
                        AnalysisInput.id.not_in(protected_input_ids),
                    )
                    .order_by(AnalysisInput.id)
                )
            )
            for analysis_input in candidates:
                try:
                    deleted_versions, deleted_objects = _delete_input(session, analysis_input)
                except (IntegrityError, _InputProtected):
                    report.blocked_input_ids.append(analysis_input.id)
                    continue
                report.deleted_inputs += 1
                report.deleted_fact_versions += deleted_versions
                report.deleted_fact_objects += deleted_objects

            deleted_versions, deleted_objects = _delete_orphan_versions(session, project_id)
            report.deleted_fact_versions += deleted_versions
            report.deleted_fact_objects += deleted_objects
            storage_keys, _blocked_artifacts = _delete_unreferenced_artifacts(session, project_id)
            report.deleted_artifact_rows = len(storage_keys)

            # A job may be queued while cleanup is running. The advisory lock prevents it from
            # being claimed; this final check rolls back rather than racing its future input.
            if _active_jobs(session, project_id):
                raise _CleanupAborted("active_jobs_queued_during_cleanup")
    except _CleanupAborted as exc:
        return CleanupReport(project_id=project_id, skipped_reason=str(exc))

    report.deleted_files, report.file_failures = _delete_artifact_files(artifact_root, storage_keys)
    return report


def run() -> None:
    parser = argparse.ArgumentParser(description="Clean unreferenced A System history")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--project-id", type=int, action="append")
    selection.add_argument("--all-projects", action="store_true")
    args = parser.parse_args()

    if args.all_projects:
        with SessionLocal() as session:
            project_ids = list(session.scalars(select(Project.id).order_by(Project.id)))
    else:
        project_ids = args.project_id
    settings = get_settings()
    reports = [
        cleanup_project_history(
            project_id=project_id,
            artifact_root=settings.artifact_root,
        )
        for project_id in project_ids
    ]
    print(json.dumps([asdict(report) for report in reports], sort_keys=True))
    if any(report.file_failures for report in reports):
        raise SystemExit(1)


if __name__ == "__main__":
    run()
