from typing import ClassVar

from sqlalchemy.orm import DeclarativeBase


class BaseB(DeclarativeBase):
    pass


class Shadow(BaseB):
    __tablename__ = "shadow_b"
    __table_args__: ClassVar[dict[str, str]] = {"schema": "business"}


def lookup() -> str:
    return "b"

