from typing import Any

from fastapi import FastAPI
from sqlalchemy import select

from . import duplicate_a
from .api import app
from .duplicate_a import Shadow
from .models import Refund


class Cache:
    def get(self, _key: str):  # type: ignore[no-untyped-def]
        return lambda function: function


cache = Cache()
dynamic_path = "/dynamic"
rebound = FastAPI()
rebound = object()


@cache.get("/cached")
def cached_value() -> str:
    return "cached"


@app.get(dynamic_path)
def dynamic_route() -> str:
    return "dynamic"


@rebound.get("/rebound")
def rebound_route() -> str:
    return "rebound"


@app.get("/ambiguous")
def ambiguous_route() -> str:
    return duplicate_a.lookup()


class PlainRecord:
    __tablename__ = "not_a_sqlalchemy_table"


def select(value: Any) -> Any:  # noqa: F811 - deliberate import shadowing boundary
    return value


def custom_select() -> Any:
    return select(Refund)


def ambiguous_model() -> Any:
    return select(Shadow)


class Bag:
    def add(self, value: Any) -> Any:
        return value


def custom_add(bag: Bag) -> Any:
    return bag.add(Refund)


class Session:
    def query(self, value: Any) -> Any:
        return value


def custom_session_query(session: Session) -> Any:
    return session.query(Refund)

