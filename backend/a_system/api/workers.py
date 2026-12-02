from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import UserContext, current_user
from ..config import Settings, get_settings
from ..database import get_session
from ..errors import AppError
from ..models import WorkerHeartbeat
from ..schemas import PROBLEM_RESPONSE, WorkerHeartbeatOut

router = APIRouter(tags=["Operations"])
DbSession = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[UserContext, Depends(current_user)]


@router.get(
    "/workers",
    response_model=list[WorkerHeartbeatOut],
    responses={403: PROBLEM_RESPONSE},
)
def list_workers(
    session: DbSession,
    user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[WorkerHeartbeatOut]:
    if user.role != "admin":
        raise AppError(403, "permission_denied", "Permission denied")
    now = datetime.now(UTC)
    stale_before = now - timedelta(seconds=settings.worker_lease_seconds)
    rows = session.scalars(
        select(WorkerHeartbeat).order_by(
            WorkerHeartbeat.heartbeat_at.desc(), WorkerHeartbeat.worker_id
        )
    )
    result: list[WorkerHeartbeatOut] = []
    for row in rows:
        last_heartbeat = row.heartbeat_at
        if last_heartbeat.tzinfo is None:
            last_heartbeat = last_heartbeat.replace(tzinfo=UTC)
        result.append(
            WorkerHeartbeatOut(
                worker_id=row.worker_id,
                version=row.version,
                current_job_id=row.current_job_id,
                last_heartbeat=last_heartbeat,
                stale=last_heartbeat < stale_before,
            )
        )
    return result
