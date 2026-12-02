from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from .database import get_session
from .service import request_refund

app = FastAPI()


@app.post("/refunds/{request_no}")
def post_refund(
    request_no: str,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    refund = request_refund(session, request_no)
    return {"id": refund.id, "request_no": refund.request_no, "status": refund.status}

