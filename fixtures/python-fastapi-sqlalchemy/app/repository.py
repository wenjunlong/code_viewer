from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from .models import Refund


def find_by_request_no(session: Session, request_no: str) -> Refund | None:
    statement = select(Refund).where(Refund.request_no == request_no)
    return session.scalar(statement)


def save_refund(session: Session, request_no: str) -> Refund:
    statement = (
        insert(Refund)
        .values(request_no=request_no, status="ACCEPTED")
        .returning(Refund)
    )
    return session.scalar(statement)

