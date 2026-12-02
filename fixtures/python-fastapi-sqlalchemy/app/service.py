from sqlalchemy.orm import Session

from .models import Refund
from .repository import find_by_request_no, save_refund


def request_refund(session: Session, request_no: str) -> Refund:
    existing = find_by_request_no(session, request_no)
    if existing is not None:
        return existing
    return save_refund(session, request_no)

