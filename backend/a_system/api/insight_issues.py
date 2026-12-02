from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import UserContext, current_user, require_admin, require_feedback_writer
from ..database import get_session
from ..errors import AppError, conflict, not_found
from ..models import (
    FactObject,
    InsightIssue,
    InsightIssueEvent,
    Project,
    ProjectState,
    Publication,
    ReadDocument,
)
from ..schemas import (
    PROBLEM_RESPONSE,
    InsightIssueComment,
    InsightIssueCreate,
    InsightIssueEventOut,
    InsightIssueOut,
    InsightIssueStatusUpdate,
    InsightIssueSummary,
)

router = APIRouter(prefix="/projects/{project_id}/insight-issues", tags=["Insight feedback"])
DbSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[UserContext, Depends(current_user)]
FeedbackWriter = Annotated[UserContext, Depends(require_feedback_writer)]
Admin = Annotated[UserContext, Depends(require_admin)]


def _project(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None or project.disabled_at is not None:
        raise not_found("project")
    return project


def _issue(session: Session, project_id: int, issue_id: int, *, lock: bool = False) -> InsightIssue:
    statement = select(InsightIssue).where(
        InsightIssue.id == issue_id, InsightIssue.project_id == project_id
    )
    if lock:
        statement = statement.with_for_update()
    issue = session.scalar(statement)
    if issue is None:
        raise not_found("insight issue")
    return issue


def _events(
    session: Session,
    issue_id: int,
    *,
    cursor: int | None = None,
    limit: int = 100,
) -> tuple[list[InsightIssueEvent], int | None]:
    statement = select(InsightIssueEvent).where(InsightIssueEvent.issue_id == issue_id)
    if cursor is not None:
        statement = statement.where(InsightIssueEvent.id < cursor)
    descending = list(
        session.scalars(statement.order_by(InsightIssueEvent.id.desc()).limit(limit + 1))
    )
    has_more = len(descending) > limit
    page = descending[:limit]
    next_cursor = page[-1].id if has_more else None
    page.reverse()
    return page, next_cursor


def _current_target_id(session: Session, issue: InsightIssue) -> int | None:
    state = session.get(ProjectState, issue.project_id)
    if state is None or state.current_publication_id is None:
        return None
    target = session.scalar(
        select(FactObject).where(
            FactObject.project_id == issue.project_id,
            FactObject.stable_key == issue.target_stable_key,
        )
    )
    if target is None:
        return None
    document = session.get(
        ReadDocument,
        (state.current_publication_id, issue.target_kind, str(target.id)),
    )
    return target.id if document is not None else None


def _summary(session: Session, issue: InsightIssue) -> InsightIssueSummary:
    summary = InsightIssueSummary.model_validate(issue).model_dump()
    summary["current_target_id"] = _current_target_id(session, issue)
    return InsightIssueSummary(**summary)


def _out(
    session: Session,
    issue: InsightIssue,
    *,
    event_cursor: int | None = None,
    event_limit: int = 100,
) -> InsightIssueOut:
    summary = _summary(session, issue).model_dump()
    events, next_cursor = _events(
        session, issue.id, cursor=event_cursor, limit=event_limit
    )
    return InsightIssueOut(
        **summary,
        events=[InsightIssueEventOut.model_validate(item) for item in events],
        events_next_cursor=next_cursor,
    )


def _expected_revision(value: str | None) -> int:
    if not value or len(value) < 3 or value[0] != '"' or value[-1] != '"':
        raise AppError(428, "revision_required", "If-Match revision is required")
    try:
        return int(value[1:-1])
    except ValueError as exc:
        raise AppError(400, "invalid_revision", "Invalid If-Match revision") from exc


def _evidence_refs(value: Any, selected: set[int], result: dict[int, dict[str, Any]]) -> None:
    if isinstance(value, dict):
        evidence_items = value.get("evidence")
        if isinstance(evidence_items, list):
            for item in evidence_items:
                if not isinstance(item, dict):
                    continue
                evidence_id = item.get("id")
                kind = item.get("kind")
                label = item.get("label")
                if (
                    isinstance(evidence_id, int)
                    and evidence_id in selected
                    and isinstance(kind, str)
                    and kind
                    and isinstance(label, str)
                    and label
                ):
                    canonical = {"id": evidence_id, "kind": kind, "label": label}
                    previous = result.setdefault(evidence_id, canonical)
                    if previous != canonical:
                        raise AppError(
                            500,
                            "published_claim_invalid",
                            "Published insight claim has conflicting evidence",
                        )
        for key, item in value.items():
            if key != "evidence":
                _evidence_refs(item, selected, result)
    elif isinstance(value, list):
        for item in value:
            _evidence_refs(item, selected, result)


def _claim_snapshot(
    session: Session, project_id: int, payload: InsightIssueCreate
) -> tuple[FactObject, dict[str, Any], str]:
    _project(session, project_id)
    state = session.scalar(
        select(ProjectState)
        .where(ProjectState.project_id == project_id)
        .with_for_update()
    )
    publication = session.get(Publication, state.current_publication_id) if state else None
    if publication is None or publication.project_id != project_id:
        raise AppError(404, "not_published", "Project has no published analysis")
    if publication.sequence != payload.publication_sequence:
        raise AppError(
            409,
            "publication_changed",
            "The project publication has changed",
            f"Requested {payload.publication_sequence}, current is {publication.sequence}",
        )
    target = session.get(FactObject, payload.target_id)
    if target is None or target.project_id != project_id:
        raise not_found("insight target")
    document = session.get(
        ReadDocument,
        (publication.id, payload.target_kind, str(payload.target_id)),
    )
    if document is None:
        raise not_found("published insight target")
    explanation = document.payload.get("explanation")
    claims = explanation.get("claims") if isinstance(explanation, dict) else None
    if not isinstance(claims, list) or payload.claim_index >= len(claims):
        raise AppError(422, "claim_not_found", "Published insight claim was not found")
    claim = claims[payload.claim_index]
    expected = {"kind", "text", "support_level", "evidence_ids"}
    if not isinstance(claim, dict) or set(claim) != expected:
        raise AppError(500, "published_claim_invalid", "Published insight claim is invalid")
    if (
        claim.get("kind")
        not in {
            "input",
            "output",
            "responsibility",
            "condition",
            "state",
            "exception",
            "issue",
        }
        or not isinstance(claim.get("text"), str)
        or not claim["text"].strip()
        or claim.get("support_level") not in {"supported", "inferred", "unknown"}
        or not isinstance(claim.get("evidence_ids"), list)
        or any(not isinstance(item, int) for item in claim["evidence_ids"])
    ):
        raise AppError(500, "published_claim_invalid", "Published insight claim is invalid")
    canonical = json.dumps(
        claim, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    claim_hash = hashlib.sha256(canonical).hexdigest()
    selected = set(claim["evidence_ids"])
    evidence: dict[int, dict[str, Any]] = {}
    _evidence_refs(document.payload, selected, evidence)
    missing_evidence = sorted(selected - evidence.keys())
    if missing_evidence:
        raise AppError(
            500,
            "published_claim_invalid",
            "Published insight claim references unavailable evidence",
            f"Missing evidence ids: {missing_evidence}",
        )
    snapshot = {
        "target_id": payload.target_id,
        "target_kind": payload.target_kind,
        "target_title": document.payload.get("title")
        or document.payload.get("qualified_name"),
        "claim_index": payload.claim_index,
        "claim": claim,
        "evidence": [evidence[key] for key in sorted(evidence)],
    }
    return target, snapshot, claim_hash


@router.get("", response_model=list[InsightIssueSummary])
def list_insight_issues(
    project_id: int,
    session: DbSession,
    _user: CurrentUser,
    issue_status: Annotated[Literal["open", "resolved"] | None, Query(alias="status")] = None,
    target_kind: Literal["flow", "data_object"] | None = None,
    target_id: Annotated[int | None, Query(ge=1)] = None,
    cursor: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[InsightIssueSummary]:
    _project(session, project_id)
    statement = select(InsightIssue).where(InsightIssue.project_id == project_id)
    if issue_status is not None:
        statement = statement.where(InsightIssue.status == issue_status)
    if target_id is not None:
        if target_kind is None:
            raise AppError(422, "target_kind_required", "target_kind is required with target_id")
        target = session.get(FactObject, target_id)
        if target is None or target.project_id != project_id:
            raise not_found("insight target")
        statement = statement.where(
            InsightIssue.target_kind == target_kind,
            InsightIssue.target_stable_key == target.stable_key,
        )
    elif target_kind is not None:
        statement = statement.where(InsightIssue.target_kind == target_kind)
    if cursor is not None:
        statement = statement.where(InsightIssue.id < cursor)
    rows = session.scalars(
        statement.order_by(InsightIssue.id.desc()).limit(limit)
    )
    return [_summary(session, item) for item in rows]


@router.post(
    "",
    response_model=InsightIssueOut,
    status_code=status.HTTP_201_CREATED,
    responses={409: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
def create_insight_issue(
    project_id: int,
    payload: InsightIssueCreate,
    session: DbSession,
    user: FeedbackWriter,
    response: Response,
) -> InsightIssueOut:
    target, snapshot, claim_hash = _claim_snapshot(session, project_id, payload)
    existing = session.scalar(
        select(InsightIssue).where(
            InsightIssue.project_id == project_id,
            InsightIssue.target_stable_key == target.stable_key,
            InsightIssue.source_claim_hash == claim_hash,
        )
    )
    if existing is not None:
        raise conflict("insight_issue_exists", "This published insight is already tracked")
    issue = InsightIssue(
        project_id=project_id,
        target_kind=payload.target_kind,
        source_target_id=payload.target_id,
        target_stable_key=target.stable_key,
        source_publication_sequence=payload.publication_sequence,
        source_claim_hash=claim_hash,
        source_snapshot=snapshot,
        status="open",
        revision=1,
        created_by=user.subject,
    )
    session.add(issue)
    try:
        session.flush()
        session.add(
            InsightIssueEvent(
                issue_id=issue.id,
                event_kind="reported",
                note=payload.note,
                actor=user.subject,
            )
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict("insight_issue_exists", "This published insight is already tracked") from exc
    response.headers["ETag"] = f'"{issue.revision}"'
    return _out(session, issue)


@router.get("/{issue_id}", response_model=InsightIssueOut)
def get_insight_issue(
    project_id: int,
    issue_id: int,
    session: DbSession,
    _user: CurrentUser,
    response: Response,
    event_cursor: Annotated[int | None, Query(ge=1)] = None,
    event_limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> InsightIssueOut:
    _project(session, project_id)
    issue = _issue(session, project_id, issue_id)
    response.headers["ETag"] = f'"{issue.revision}"'
    return _out(
        session,
        issue,
        event_cursor=event_cursor,
        event_limit=event_limit,
    )


@router.post(
    "/{issue_id}/comments",
    response_model=InsightIssueOut,
    status_code=status.HTTP_201_CREATED,
)
def comment_on_insight_issue(
    project_id: int,
    issue_id: int,
    payload: InsightIssueComment,
    session: DbSession,
    user: FeedbackWriter,
    response: Response,
) -> InsightIssueOut:
    _project(session, project_id)
    issue = _issue(session, project_id, issue_id, lock=True)
    issue.revision += 1
    issue.updated_at = datetime.now(UTC)
    session.add(
        InsightIssueEvent(
            issue_id=issue.id,
            event_kind="commented",
            note=payload.note,
            actor=user.subject,
        )
    )
    session.commit()
    response.headers["ETag"] = f'"{issue.revision}"'
    return _out(session, issue)


@router.patch("/{issue_id}", response_model=InsightIssueOut, responses={412: PROBLEM_RESPONSE})
def update_insight_issue_status(
    project_id: int,
    issue_id: int,
    payload: InsightIssueStatusUpdate,
    session: DbSession,
    admin: Admin,
    response: Response,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> InsightIssueOut:
    _project(session, project_id)
    expected = _expected_revision(if_match)
    issue = _issue(session, project_id, issue_id, lock=True)
    if issue.revision != expected:
        raise AppError(412, "revision_changed", "Insight issue revision changed")
    if issue.status == payload.status:
        raise conflict("insight_issue_status_unchanged", "Insight issue already has that status")
    issue.status = payload.status
    issue.revision += 1
    issue.updated_at = datetime.now(UTC)
    event_kind = "resolved" if payload.status == "resolved" else "reopened"
    if payload.status == "resolved":
        issue.resolved_by = admin.subject
        issue.resolved_at = datetime.now(UTC)
    else:
        issue.resolved_by = None
        issue.resolved_at = None
    session.add(
        InsightIssueEvent(
            issue_id=issue.id,
            event_kind=event_kind,
            note=payload.note,
            actor=admin.subject,
        )
    )
    session.commit()
    response.headers["ETag"] = f'"{issue.revision}"'
    return _out(session, issue)
