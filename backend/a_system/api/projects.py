from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import UserContext, current_user, require_admin
from ..config import Settings, get_settings
from ..database import get_session
from ..database_capture import test_postgresql_connection
from ..errors import AppError, conflict, not_found
from ..models import (
    AnalysisJob,
    DatabaseConnection,
    Project,
    ProjectState,
    Publication,
    Repository,
)
from ..path_security import resolve_allowed_repository
from ..schemas import (
    PROBLEM_RESPONSE,
    ConnectionTestResult,
    DatabaseConnectionCreate,
    DatabaseConnectionOut,
    DatabaseConnectionUpdate,
    JobSummary,
    ProjectCreate,
    ProjectDetail,
    ProjectOut,
    ProjectPage,
    ProjectUpdate,
    PublicationRef,
    RepositoryCreate,
    RepositoryOut,
    RepositoryUpdate,
)

router = APIRouter(prefix="/projects", tags=["Projects"])
DbSession = Annotated[Session, Depends(get_session)]
Admin = Annotated[UserContext, Depends(require_admin)]
CurrentUser = Annotated[UserContext, Depends(current_user)]


def _project_or_404(session: Session, project_id: int, *, for_update: bool = False) -> Project:
    statement = select(Project).where(Project.id == project_id)
    if for_update:
        statement = statement.with_for_update()
    project = session.scalar(statement)
    if project is None or project.disabled_at is not None:
        raise not_found("project")
    return project


def _expected_revision(value: str | None) -> int:
    if not value or len(value) < 3 or value[0] != '"' or value[-1] != '"':
        raise AppError(428, "revision_required", "If-Match revision is required")
    try:
        return int(value[1:-1])
    except ValueError as exc:
        raise AppError(400, "invalid_revision", "Invalid If-Match revision") from exc


def _project_out(
    session: Session, project: Project, *, include_analysis_status: bool
) -> ProjectOut:
    state = session.get(ProjectState, project.id)
    result = ProjectOut.model_validate(project)
    result.current_publication_id = state.current_publication_id if state else None
    if state and state.current_publication_id:
        publication = session.get(Publication, state.current_publication_id)
        if publication is not None:
            result.current_publication = PublicationRef.model_validate(publication)
    if include_analysis_status:
        active_job = session.scalar(
            select(AnalysisJob)
            .where(
                AnalysisJob.project_id == project.id,
                AnalysisJob.status.in_(("queued", "running")),
            )
            .order_by(AnalysisJob.created_at.desc())
        )
        if active_job is not None:
            progress = active_job.progress or {}
            result.analysis_status = JobSummary(
                id=active_job.id,
                status=active_job.status,
                stage=str(progress.get("stage", "queued")),
                message=progress.get("message"),
            )
    return result


def _repository_out(repository: Repository) -> RepositoryOut:
    result = RepositoryOut.model_validate(repository)
    result.local_path = Path(repository.local_path).name
    return result


@router.get("", response_model=ProjectPage)
def list_projects(
    session: DbSession,
    user: CurrentUser,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ProjectPage:
    last_id = 0
    if cursor is not None:
        try:
            last_id = int(base64.urlsafe_b64decode(cursor.encode() + b"===").decode())
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise AppError(400, "invalid_cursor", "Cursor is invalid") from exc
        if last_id < 0:
            raise AppError(400, "invalid_cursor", "Cursor is invalid")
    projects = list(
        session.scalars(
            select(Project)
            .where(Project.disabled_at.is_(None), Project.id > last_id)
            .order_by(Project.id)
            .limit(limit + 1)
        )
    )
    has_more = len(projects) > limit
    selected = projects[:limit]
    next_cursor = None
    if has_more:
        next_cursor = base64.urlsafe_b64encode(str(selected[-1].id).encode()).decode().rstrip("=")
    return ProjectPage(
        items=[
            _project_out(session, item, include_analysis_status=user.role == "admin")
            for item in selected
        ],
        next_cursor=next_cursor,
    )


@router.post(
    "",
    response_model=ProjectOut,
    status_code=status.HTTP_201_CREATED,
    responses={422: PROBLEM_RESPONSE},
)
def create_project(payload: ProjectCreate, session: DbSession, _admin: Admin) -> ProjectOut:
    project = Project(**payload.model_dump())
    session.add(project)
    try:
        session.flush()
        session.add(ProjectState(project_id=project.id))
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict("project_slug_exists", "A project with this slug already exists") from exc
    return _project_out(session, project, include_analysis_status=True)


@router.get("/{project_id}", response_model=ProjectDetail)
def get_project(
    project_id: int,
    session: DbSession,
    response: Response,
    user: CurrentUser,
) -> ProjectDetail:
    project = _project_or_404(session, project_id)
    repositories: list[RepositoryOut] = []
    database_connections: list[DatabaseConnectionOut] = []
    if user.role == "admin":
        repositories = [
            _repository_out(item)
            for item in session.scalars(
                select(Repository)
                .where(Repository.project_id == project_id)
                .order_by(Repository.id)
            )
        ]
        database_connections = [
            DatabaseConnectionOut.model_validate(item)
            for item in session.scalars(
                select(DatabaseConnection)
                .where(DatabaseConnection.project_id == project_id)
                .order_by(DatabaseConnection.id)
            )
        ]
    result = ProjectDetail(
        **_project_out(
            session, project, include_analysis_status=user.role == "admin"
        ).model_dump(),
        repositories=repositories,
        database_connections=database_connections,
    )
    response.headers["ETag"] = f'"{project.config_revision}"'
    return result


@router.patch(
    "/{project_id}",
    response_model=ProjectOut,
    responses={412: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE, 428: PROBLEM_RESPONSE},
)
def update_project(
    project_id: int,
    payload: ProjectUpdate,
    session: DbSession,
    _admin: Admin,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ProjectOut:
    project = _project_or_404(session, project_id, for_update=True)
    if project.config_revision != _expected_revision(if_match):
        raise AppError(412, "revision_changed", "Configuration has changed")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, key, value)
    project.config_revision += 1
    session.commit()
    return _project_out(session, project, include_analysis_status=True)


@router.post(
    "/{project_id}/repositories", response_model=RepositoryOut, status_code=status.HTTP_201_CREATED
)
def create_repository(
    project_id: int,
    payload: RepositoryCreate,
    session: DbSession,
    _admin: Admin,
    settings: Annotated[Settings, Depends(get_settings)],
) -> RepositoryOut:
    _project_or_404(session, project_id)
    if payload.database_connection_id is not None:
        connection = session.get(DatabaseConnection, payload.database_connection_id)
        if connection is None or connection.project_id != project_id:
            raise not_found("database connection")
    resolved = resolve_allowed_repository(payload.local_path, settings.allowed_repository_roots)
    repository = Repository(
        project_id=project_id,
        name=payload.name,
        local_path=str(resolved),
        include_globs=payload.include_globs,
        exclude_globs=payload.exclude_globs,
        database_connection_id=payload.database_connection_id,
    )
    session.add(repository)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict("repository_exists", "Repository name or path already exists") from exc
    return _repository_out(repository)


@router.patch(
    "/{project_id}/repositories/{repository_id}",
    response_model=RepositoryOut,
    responses={412: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE, 428: PROBLEM_RESPONSE},
)
def update_repository(
    project_id: int,
    repository_id: int,
    payload: RepositoryUpdate,
    session: DbSession,
    _admin: Admin,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> RepositoryOut:
    _project_or_404(session, project_id)
    repository = session.scalar(
        select(Repository).where(Repository.id == repository_id).with_for_update()
    )
    if repository is None or repository.project_id != project_id:
        raise not_found("repository")
    if repository.config_revision != _expected_revision(if_match):
        raise AppError(412, "revision_changed", "Configuration has changed")
    changes = payload.model_dump(exclude_unset=True)
    if "database_connection_id" in changes and changes["database_connection_id"] is not None:
        connection = session.get(DatabaseConnection, changes["database_connection_id"])
        if connection is None or connection.project_id != project_id:
            raise not_found("database connection")
    for key, value in changes.items():
        setattr(repository, key, value)
    repository.config_revision += 1
    session.commit()
    return _repository_out(repository)


@router.post(
    "/{project_id}/database-connections",
    response_model=DatabaseConnectionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_database_connection(
    project_id: int,
    payload: DatabaseConnectionCreate,
    session: DbSession,
    _admin: Admin,
) -> DatabaseConnectionOut:
    _project_or_404(session, project_id)
    connection = DatabaseConnection(
        project_id=project_id, engine="postgresql", **payload.model_dump()
    )
    session.add(connection)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict("connection_exists", "A connection with this name already exists") from exc
    return DatabaseConnectionOut.model_validate(connection)


@router.patch(
    "/{project_id}/database-connections/{connection_id}",
    response_model=DatabaseConnectionOut,
    responses={412: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE, 428: PROBLEM_RESPONSE},
)
def update_database_connection(
    project_id: int,
    connection_id: int,
    payload: DatabaseConnectionUpdate,
    session: DbSession,
    _admin: Admin,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> DatabaseConnectionOut:
    _project_or_404(session, project_id)
    connection = session.scalar(
        select(DatabaseConnection).where(DatabaseConnection.id == connection_id).with_for_update()
    )
    if connection is None or connection.project_id != project_id:
        raise not_found("database connection")
    if connection.config_revision != _expected_revision(if_match):
        raise AppError(412, "revision_changed", "Configuration has changed")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(connection, key, value)
    connection.config_revision += 1
    session.commit()
    return DatabaseConnectionOut.model_validate(connection)


@router.post(
    "/{project_id}/database-connections/{connection_id}/test",
    response_model=ConnectionTestResult,
)
def test_database_connection(
    project_id: int,
    connection_id: int,
    session: DbSession,
    _admin: Admin,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ConnectionTestResult:
    _project_or_404(session, project_id)
    connection = session.get(DatabaseConnection, connection_id)
    if connection is None or connection.project_id != project_id:
        raise not_found("database connection")
    return ConnectionTestResult.model_validate(
        test_postgresql_connection(connection, settings.allowed_database_networks)
    )
