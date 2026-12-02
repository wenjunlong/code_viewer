from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..artifacts import ArtifactStore
from ..auth import UserContext, current_user, require_admin, require_feedback_writer
from ..config import Settings, get_settings
from ..database import get_session
from ..errors import AppError, not_found
from ..investigations import investigation_budget, model_config_hash
from ..models import (
    AnalysisJob,
    Artifact,
    FactObject,
    InputFact,
    Investigation,
    InvestigationClaim,
    InvestigationClaimEvidence,
    InvestigationStep,
    Project,
    ProjectState,
    Publication,
    ReadDocument,
)
from ..schemas import (
    PROBLEM_RESPONSE,
    InvestigationClaimOut,
    InvestigationCreate,
    InvestigationOut,
    InvestigationPage,
    InvestigationStepOut,
    InvestigationStepPage,
    JobOut,
)
from .jobs import _existing_job_for_operation, _persist_new_job

router = APIRouter(tags=["Investigations"])
DbSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[UserContext, Depends(current_user)]
Writer = Annotated[UserContext, Depends(require_feedback_writer)]
Admin = Annotated[UserContext, Depends(require_admin)]


def _expected_sequence(value: str | None) -> int:
    if not value or len(value) < 3 or value[0] != '"' or value[-1] != '"':
        raise AppError(428, "revision_required", "If-Match publication sequence is required")
    try:
        return int(value[1:-1])
    except ValueError as exc:
        raise AppError(400, "invalid_revision", "Invalid If-Match publication sequence") from exc


def _publication(session: Session, project_id: int, sequence: int) -> Publication:
    publication = session.scalar(
        select(Publication).where(
            Publication.project_id == project_id,
            Publication.sequence == sequence,
        )
    )
    if publication is None:
        raise not_found("publication")
    return publication


def _result(
    session: Session, settings: Settings, investigation: Investigation
) -> dict[str, Any] | None:
    if investigation.result_artifact_id is None:
        return None
    artifact = session.get(Artifact, investigation.result_artifact_id)
    if artifact is None or artifact.project_id != investigation.project_id:
        raise AppError(500, "artifact_unavailable", "Investigation result is unavailable")
    try:
        return json.loads(ArtifactStore(settings.artifact_root).read(artifact))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise AppError(500, "artifact_unavailable", "Investigation result is unavailable") from exc


def _claim_out(session: Session, claim: InvestigationClaim) -> InvestigationClaimOut:
    evidence_ids = list(
        session.scalars(
            select(InvestigationClaimEvidence.evidence_id)
            .where(InvestigationClaimEvidence.claim_id == claim.id)
            .order_by(InvestigationClaimEvidence.evidence_id)
        )
    )
    return InvestigationClaimOut(
        id=claim.id,
        sequence=claim.sequence,
        claim_kind=claim.claim_kind,
        statement=claim.statement,
        support_level=claim.support_level,
        evidence_ids=evidence_ids,
        fact_keys=claim.fact_keys,
        relation_keys=claim.relation_keys,
        counter_evidence_ids=claim.counter_evidence_ids,
        limitations=claim.limitations,
    )


def _out(
    session: Session,
    settings: Settings,
    investigation: Investigation,
    *,
    include_detail: bool = True,
) -> InvestigationOut:
    publication = session.get(Publication, investigation.publication_id)
    if publication is None:
        raise AppError(500, "publication_unavailable", "Investigation publication is unavailable")
    claims = (
        list(
            session.scalars(
                select(InvestigationClaim)
                .where(InvestigationClaim.investigation_id == investigation.id)
                .order_by(InvestigationClaim.sequence)
            )
        )
        if include_detail
        else []
    )
    return InvestigationOut(
        id=investigation.id,
        project_id=investigation.project_id,
        publication_id=investigation.publication_id,
        publication_sequence=publication.sequence,
        input_id=investigation.input_id,
        job_id=investigation.job_id,
        base_publication_id=investigation.base_publication_id,
        investigation_kind=investigation.investigation_kind,
        question=investigation.question,
        target_kind=investigation.target_kind,
        target_key=investigation.target_key,
        status=investigation.status,
        policy_version=investigation.policy_version,
        budget=investigation.budget,
        result_sha256=investigation.result_sha256,
        result=_result(session, settings, investigation) if include_detail else None,
        claims=[_claim_out(session, claim) for claim in claims],
        stop_reason=investigation.stop_reason,
        created_by=investigation.created_by,
        created_at=investigation.created_at,
        started_at=investigation.started_at,
        finished_at=investigation.finished_at,
    )


@router.post(
    "/projects/{project_id}/investigations",
    response_model=InvestigationOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: PROBLEM_RESPONSE},
)
def create_investigation(
    project_id: int,
    payload: InvestigationCreate,
    session: DbSession,
    user: Writer,
    settings: Annotated[Settings, Depends(get_settings)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)],
) -> InvestigationOut:
    project = session.get(Project, project_id)
    if project is None or project.disabled_at is not None:
        raise not_found("project")
    if payload.kind == "refinement" and user.role != "admin":
        raise AppError(403, "permission_denied", "Permission denied")
    if not settings.model_base_url or not settings.model_name:
        raise AppError(409, "model_not_configured", "Model provider is not configured")
    if settings.max_active_jobs < 2:
        raise AppError(
            409,
            "investigation_capacity_unavailable",
            "Investigations require at least two worker slots",
        )
    existing_job = _existing_job_for_operation(session, project_id, idempotency_key, "investigate")
    if existing_job is not None:
        existing = session.scalar(
            select(Investigation).where(Investigation.job_id == existing_job.id)
        )
        if existing is None:
            raise AppError(500, "investigation_invalid", "Investigation state is invalid")
        return _out(session, settings, existing)
    publication = _publication(session, project_id, payload.publication_sequence)
    active_limit = 10 if user.role == "admin" else 2
    active_count = session.scalar(
        select(func.count())
        .select_from(Investigation)
        .where(
            Investigation.project_id == project_id,
            Investigation.created_by == user.subject,
            Investigation.status.in_(["queued", "running"]),
        )
    )
    if (active_count or 0) >= active_limit:
        raise AppError(
            409,
            "investigation_quota_exceeded",
            "Too many investigations are already active",
        )
    base_publication = (
        _publication(session, project_id, payload.base_publication_sequence)
        if payload.base_publication_sequence is not None
        else None
    )
    if base_publication is not None and base_publication.sequence == publication.sequence:
        raise AppError(409, "publication_range_invalid", "Impact publications must differ")
    target_kind = payload.target.kind if payload.target is not None else None
    target_key = None
    if payload.target is not None:
        target_key = payload.target.key or str(payload.target.id)
        if payload.target.kind in {"flow", "data_object"}:
            if payload.target.id is None:
                raise AppError(422, "target_invalid", "Published targets require an id")
            target_document = session.get(
                ReadDocument,
                (publication.id, payload.target.kind, str(payload.target.id)),
            )
            if target_document is None or target_document.project_id != project_id:
                raise not_found("investigation target")
        else:
            if payload.target.key is None:
                raise AppError(422, "target_invalid", "Fact targets require a stable key")
            fact = session.scalar(
                select(FactObject)
                .join(InputFact, InputFact.object_id == FactObject.id)
                .where(
                    FactObject.project_id == project_id,
                    FactObject.stable_key == payload.target.key,
                    InputFact.input_id == publication.input_id,
                )
            )
            if fact is None:
                raise not_found("investigation target")
    job = AnalysisJob(
        project_id=project_id,
        input_id=publication.input_id,
        job_kind="investigate",
        idempotency_key=idempotency_key,
        created_by=user.subject,
        progress={
            "stage": "queued",
            "completed_units": 0,
            "total_units": settings.investigation_max_steps,
            "message": "Investigation queued",
        },
    )
    session.add(job)
    session.flush()
    investigation = Investigation(
        project_id=project_id,
        publication_id=publication.id,
        input_id=publication.input_id,
        job_id=job.id,
        base_publication_id=base_publication.id if base_publication is not None else None,
        investigation_kind=payload.kind,
        question=payload.question,
        target_kind=target_kind,
        target_key=target_key,
        status="queued",
        policy_version=1,
        model_config_hash=model_config_hash(settings),
        budget=investigation_budget(settings),
        created_by=user.subject,
    )
    session.add(investigation)
    persisted_job = _persist_new_job(session, job, project_id, idempotency_key)
    persisted_investigation = session.scalar(
        select(Investigation).where(Investigation.job_id == persisted_job.id)
    )
    if persisted_investigation is None:
        raise AppError(500, "investigation_invalid", "Investigation state is invalid")
    return _out(session, settings, persisted_investigation)


@router.get("/projects/{project_id}/investigations", response_model=InvestigationPage)
def list_investigations(
    project_id: int,
    session: DbSession,
    _user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
    cursor: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 20,
) -> InvestigationPage:
    statement = select(Investigation).where(Investigation.project_id == project_id)
    if cursor is not None:
        statement = statement.where(Investigation.id < cursor)
    rows = list(session.scalars(statement.order_by(Investigation.id.desc()).limit(limit + 1)))
    return InvestigationPage(
        items=[_out(session, settings, item, include_detail=False) for item in rows[:limit]],
        next_cursor=rows[limit].id if len(rows) > limit else None,
    )


@router.get(
    "/projects/{project_id}/investigations/{investigation_id}",
    response_model=InvestigationOut,
)
def get_investigation(
    project_id: int,
    investigation_id: int,
    session: DbSession,
    _user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvestigationOut:
    investigation = session.get(Investigation, investigation_id)
    if investigation is None or investigation.project_id != project_id:
        raise not_found("investigation")
    return _out(session, settings, investigation)


@router.get(
    "/projects/{project_id}/investigations/{investigation_id}/steps",
    response_model=InvestigationStepPage,
)
def list_investigation_steps(
    project_id: int,
    investigation_id: int,
    session: DbSession,
    _user: CurrentUser,
    cursor: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> InvestigationStepPage:
    investigation = session.get(Investigation, investigation_id)
    if investigation is None or investigation.project_id != project_id:
        raise not_found("investigation")
    statement = select(InvestigationStep).where(
        InvestigationStep.investigation_id == investigation.id
    )
    if cursor is not None:
        statement = statement.where(InvestigationStep.sequence > cursor)
    rows = list(session.scalars(statement.order_by(InvestigationStep.sequence).limit(limit + 1)))
    return InvestigationStepPage(
        items=[
            InvestigationStepOut(
                id=item.id,
                sequence=item.sequence,
                action_kind=item.action_kind,
                tool_name=item.tool_name,
                status="complete" if item.finished_at is not None else "running",
                item_count=item.item_count,
                truncated=item.truncated,
                observation_sha256=item.observation_sha256,
                started_at=item.started_at,
                finished_at=item.finished_at,
            )
            for item in rows[:limit]
        ],
        next_cursor=rows[limit].sequence if len(rows) > limit else None,
    )


@router.post(
    "/projects/{project_id}/investigations/{investigation_id}/cancel",
    response_model=JobOut,
)
def cancel_investigation(
    project_id: int,
    investigation_id: int,
    session: DbSession,
    user: Writer,
) -> JobOut:
    investigation = session.get(Investigation, investigation_id)
    if investigation is None or investigation.project_id != project_id:
        raise not_found("investigation")
    if user.role != "admin" and investigation.created_by != user.subject:
        raise AppError(403, "permission_denied", "Permission denied")
    job = session.get(AnalysisJob, investigation.job_id)
    if job is None:
        raise not_found("job")
    if job.status in {"queued", "running"}:
        job.cancel_requested = True
        session.commit()
    return JobOut.model_validate(job)


@router.post(
    "/projects/{project_id}/investigations/{investigation_id}/apply-refinement",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: PROBLEM_RESPONSE, 428: PROBLEM_RESPONSE},
)
def apply_investigation_refinement(
    project_id: int,
    investigation_id: int,
    session: DbSession,
    admin: Admin,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> JobOut:
    expected_sequence = _expected_sequence(if_match)
    investigation = session.get(Investigation, investigation_id)
    if investigation is None or investigation.project_id != project_id:
        raise not_found("investigation")
    if investigation.investigation_kind != "refinement" or investigation.status != "succeeded":
        raise AppError(409, "refinement_not_ready", "Refinement investigation is not ready")
    existing = _existing_job_for_operation(session, project_id, idempotency_key, "generate_detail")
    if existing is not None:
        return JobOut.model_validate(existing)
    state = session.get(ProjectState, project_id)
    publication = session.get(Publication, investigation.publication_id)
    if (
        state is None
        or publication is None
        or state.current_publication_id != investigation.publication_id
        or publication.sequence != expected_sequence
    ):
        raise AppError(409, "publication_changed", "The project publication has changed")
    if investigation.target_kind not in {"flow", "data_object"}:
        raise AppError(409, "refinement_target_invalid", "Refinement target is invalid")
    try:
        target_id = int(investigation.target_key or "")
    except ValueError as exc:
        raise AppError(409, "refinement_target_invalid", "Refinement target is invalid") from exc
    document = session.get(
        ReadDocument,
        (publication.id, investigation.target_kind, str(target_id)),
    )
    if document is None:
        raise not_found("refinement target")
    job = AnalysisJob(
        project_id=project_id,
        input_id=investigation.input_id,
        job_kind="generate_detail",
        idempotency_key=idempotency_key,
        created_by=admin.subject,
        progress={
            "stage": "validate_refinement",
            "completed_units": 0,
            "total_units": 1,
            "target_kind": investigation.target_kind,
            "target_id": target_id,
            "base_publication_id": publication.id,
            "base_publication_sequence": publication.sequence,
            "refinement_investigation_id": investigation.id,
            "force": True,
        },
    )
    return JobOut.model_validate(_persist_new_job(session, job, project_id, idempotency_key))
