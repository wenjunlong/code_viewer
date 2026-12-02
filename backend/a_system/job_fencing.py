from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AnalysisJob


class JobFenceLost(RuntimeError):
    pass


def read_job_fence(
    session: Session,
    *,
    job_id: int,
    lease_owner: str,
    lease_attempt: int,
) -> AnalysisJob:
    job = session.scalar(
        select(AnalysisJob)
        .where(
            AnalysisJob.id == job_id,
            AnalysisJob.status == "running",
            AnalysisJob.lease_owner == lease_owner,
            AnalysisJob.attempt == lease_attempt,
            AnalysisJob.lease_until >= datetime.now(UTC),
        )
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise JobFenceLost("job lease was lost before the result could be committed")
    return job


def require_job_fence(
    session: Session,
    *,
    job_id: int,
    lease_owner: str,
    lease_attempt: int,
) -> AnalysisJob:
    job = session.scalar(
        select(AnalysisJob)
        .where(
            AnalysisJob.id == job_id,
            AnalysisJob.status == "running",
            AnalysisJob.lease_owner == lease_owner,
            AnalysisJob.attempt == lease_attempt,
            AnalysisJob.lease_until >= datetime.now(UTC),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise JobFenceLost("job lease was lost before the result could be committed")
    return job
