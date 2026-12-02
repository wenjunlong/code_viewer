from collections.abc import Iterator

from sqlalchemy.orm import Session


def get_session() -> Iterator[Session]:
    raise RuntimeError("acceptance fixture does not open a real application session")

