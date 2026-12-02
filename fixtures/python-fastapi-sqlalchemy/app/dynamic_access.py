from sqlalchemy import text
from sqlalchemy.orm import Session

from . import models


def load_dynamic_model(session: Session, model_name: str, table_name: str) -> object:
    model = getattr(models, model_name)
    session.execute(text(f"SELECT * FROM {table_name}"))
    return session.query(model).first()

