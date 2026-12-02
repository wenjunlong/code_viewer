from typing import ClassVar

from sqlalchemy.orm import DeclarativeBase


class BaseA(DeclarativeBase):
    pass


class Shadow(BaseA):
    __tablename__ = "shadow_a"
    __table_args__: ClassVar[dict[str, str]] = {"schema": "business"}


def lookup() -> str:
    return "a"

