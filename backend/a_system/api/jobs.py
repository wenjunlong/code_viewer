from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import UserContext, current_user, require_admin
from ..config import Settings, get_settings
from ..database import get_session
from ..errors import AppError, not_found
from ..models import (
    AnalysisInput,
    AnalysisJob,
    JobIdempotencyKey,
    ModelRun,
    Project,
    ProjectState,
    Publication,
    ReadDocument,
)
from ..schemas import PROBLEM_RESPONSE, AnalysisCreate, GenerationCreate, JobOut

router = APIRouter(tags=["Analysis"])
DbSession = Annotated[Session, Depends(get_session)]
Admin = Annotated[UserContext, Depends(require_admin)]
CurrentUser = Annotated[UserContext, Depends(current_user)]


def _job_for_key(session: Session, project_id: int, idempotency_key: str) -> AnalysisJob | None:
    aliased = session.scalar(
        select(AnalysisJob)
        .join(JobIdempotencyKey, JobIdempotencyKey.job_id == AnalysisJob.id)
        .where(
            JobIdempotencyKey.project_id == project_id,
            JobIdempotencyKey.idempotency_key == idempotency_key,
            AnalysisJob.project_id == JobIdempotencyKey.project_id,
        )
    )
    if aliased is not None:
        return aliased
    return session.scalar(
        select(AnalysisJob).where(
            AnalysisJob.project_id == project_id,
            AnalysisJob.idempotency_key == idempotency_key,
        )
    )


def _commit_idempotent_job(
    session: Session, project_id: int, idempotency_key: str, job_kind: str
) -> AnalysisJob:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = _job_for_key(session, project_id, idempotency_key)
        if existing is not None:
            if existing.job_kind != job_kind:
                raise AppError(
                    409,
                    "idempotency_key_reused",
                    "Idempotency key was already used for another operation",
                ) from exc
            return existing
        raise AppError(
            409, "job_request_conflict", "Concurrent job request conflicted"
        ) from exc
    existing = _job_for_key(session, project_id, idempotency_key)
    if existing is None:
        raise AppError(500, "job_idempotency_invalid", "Job idempotency state is invalid")
    return existing


def _persist_new_job(
    session: Session, job: AnalysisJob, project_id: int, idempotency_key: str
) -> AnalysisJob:
    session.add(job)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        existing = _job_for_key(session, project_id, idempotency_key)
        if existing is not None:
            if existing.job_kind != job.job_kind:
                raise AppError(
                    409,
                    "idempotency_key_reused",
                    "Idempotency key was already used for another operation",
                ) from exc
            return existing
        raise AppError(
            409, "job_request_conflict", "Concurrent job request conflicted"
        ) from exc
    session.add(
        JobIdempotencyKey(
            project_id=project_id,
            idempotency_key=idempotency_key,
            job_id=job.id,
        )
    )
    return _commit_idempotent_job(session, project_id, idempotency_key, job.job_kind)


def _existing_job_for_operation(
    session: Session, project_id: int, idempotency_key: str, job_kind: str
) -> AnalysisJob | None:
    existing = _job_for_key(session, project_id, idempotency_key)
    if existing is not None and existing.job_kind != job_kind:
        raise AppError(
            409,
            "idempotency_key_reused",
            "Idempotency key was already used for another operation",
        )
    return existing


@router.post(
    "/projects/{project_id}/analyses", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED
)
def create_analysis(
    project_id: int,
    payload: AnalysisCreate,
    session: DbSession,
    admin: Admin,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)],
) -> JobOut:
    project = session.scalar(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    if project is None or project.disabled_at is not None:
        raise not_found("project")
    existing = _existing_job_for_operation(
        session, project_id, idempotency_key, "analyze"
    )
    if existing is not None:
        return JobOut.model_validate(existing)
    queued = session.scalar(
        select(AnalysisJob)
        .where(
            AnalysisJob.project_id == project_id,
            AnalysisJob.job_kind == "analyze",
            AnalysisJob.status == "queued",
        )
        .order_by(AnalysisJob.created_at.desc())
        .with_for_update()
    )
    if queued is not None:
        queued.progress = {
            "stage": "snapshot",
            "completed_units": 0,
            "total_units": None,
            "message": payload.reason,
            "branch_key": payload.branch_key,
            "generate_core_understanding": payload.generate_core_understanding,
        }
        session.add(
            JobIdempotencyKey(
                project_id=project_id,
                idempotency_key=idempotency_key,
                job_id=queued.id,
            )
        )
        return JobOut.model_validate(
            _commit_idempotent_job(session, project_id, idempotency_key, "analyze")
        )
    job = AnalysisJob(
        project_id=project_id,
        job_kind="analyze",
        idempotency_key=idempotency_key,
        created_by=admin.subject,
        progress={
            "stage": "snapshot",
            "completed_units": 0,
            "total_units": None,
            "message": payload.reason,
            "branch_key": payload.branch_key,
            "generate_core_understanding": payload.generate_core_understanding,
        },
    )
    return JobOut.model_validate(
        _persist_new_job(session, job, project_id, idempotency_key)
    )


@router.post(
    "/projects/{project_id}/generation-jobs",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: PROBLEM_RESPONSE},
)
def create_generation_job(
    project_id: int,
    payload: GenerationCreate,
    session: DbSession,
    admin: Admin,
    settings: Annotated[Settings, Depends(get_settings)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)],
    publication_sequence: Annotated[int, Header(alias="X-Publication-Sequence", ge=1)],
) -> JobOut:
    existing = _existing_job_for_operation(
        session, project_id, idempotency_key, "generate_detail"
    )
    if existing is not None:
        return JobOut.model_validate(existing)
    if not settings.model_base_url or not settings.model_name:
        raise AppError(409, "model_not_configured", "Model provider is not configured")
    state = session.get(ProjectState, project_id)
    if state is None or state.current_publication_id is None:
        raise AppError(404, "not_published", "Project has no published analysis")
    publication = session.get(Publication, state.current_publication_id)
    if publication is None or publication.sequence != publication_sequence:
        raise AppError(409, "publication_changed", "The project publication has changed")
    target = session.get(
        ReadDocument,
        (publication.id, payload.target_kind, str(payload.target_id)),
    )
    if target is None:
        raise not_found("generation target")
    session.scalar(
        select(AnalysisInput)
        .where(AnalysisInput.id == publication.input_id)
        .with_for_update()
    )
    existing = _existing_job_for_operation(
        session, project_id, idempotency_key, "generate_detail"
    )
    if existing is not None:
        return JobOut.model_validate(existing)
    model_run_count = session.scalar(
        select(func.count()).select_from(ModelRun).where(ModelRun.input_id == publication.input_id)
    )
    reserved_job_count = session.scalar(
        select(func.count())
        .select_from(AnalysisJob)
        .where(
            AnalysisJob.input_id == publication.input_id,
            AnalysisJob.job_kind == "generate_detail",
            AnalysisJob.status != "cancelled",
            ~select(ModelRun.id).where(ModelRun.job_id == AnalysisJob.id).exists(),
        )
    )
    input_tokens = session.scalar(
        select(func.coalesce(func.sum(ModelRun.input_tokens), 0)).where(
            ModelRun.input_id == publication.input_id
        )
    )
    unmetered_runs = session.scalar(
        select(func.count()).select_from(ModelRun).where(
            ModelRun.input_id == publication.input_id,
            ModelRun.input_tokens.is_(None),
        )
    )
    reserved_tasks = (model_run_count or 0) + (reserved_job_count or 0)
    if (
        reserved_tasks >= settings.model_max_tasks
        or (unmetered_runs or 0) > 0
        or (input_tokens or 0) >= settings.model_max_input_tokens
    ):
        raise AppError(
            409,
            "model_budget_exhausted",
            "Model generation budget is exhausted for this analysis input",
        )
    job = AnalysisJob(
        project_id=project_id,
        input_id=publication.input_id,
        job_kind="generate_detail",
        idempotency_key=idempotency_key,
        created_by=admin.subject,
        progress={
            "stage": "explain",
            "completed_units": 0,
            "total_units": 1,
            "target_kind": payload.target_kind,
            "target_id": payload.target_id,
            "base_publication_id": publication.id,
            "base_publication_sequence": publication.sequence,
            "force": payload.force,
        },
    )
    return JobOut.model_validate(
        _persist_new_job(session, job, project_id, idempotency_key)
    )


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: int, session: DbSession, user: CurrentUser) -> JobOut:
    if user.role != "admin":
        raise AppError(403, "permission_denied", "Permission denied")
    job = session.get(AnalysisJob, job_id)
    if job is None:
        raise not_found("job")
    return JobOut.model_validate(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def cancel_job(job_id: int, session: DbSession, _admin: Admin) -> JobOut:
    job = session.get(AnalysisJob, job_id)
    if job is None:
        raise not_found("job")
    if job.status == "queued":
        job.status = "cancelled"
        job.finished_at = func.now()
    elif job.status == "running":
        job.cancel_requested = True
    session.commit()
    return JobOut.model_validate(job)
