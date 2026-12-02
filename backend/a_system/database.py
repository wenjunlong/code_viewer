from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import Settings, get_settings

SCHEMAS = ("meta", "core", "staging", "read_ui", "read_llm")


class Base(DeclarativeBase):
    pass


def create_database_engine(settings: Settings | None = None) -> Engine:
    settings = settings or get_settings()
    is_sqlite = settings.database_url.startswith("sqlite")
    kwargs: dict[str, object] = {"pool_pre_ping": True}
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False}
        kwargs["execution_options"] = {"schema_translate_map": {schema: None for schema in SCHEMAS}}
    engine = create_engine(settings.database_url, **kwargs)
    if is_sqlite:

        @event.listens_for(engine, "connect")
        def enable_sqlite_foreign_keys(dbapi_connection: object, _record: object) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


engine = create_database_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def initialize_database(target_engine: Engine | None = None) -> None:
    from . import models  # noqa: F401

    target_engine = target_engine or engine
    if target_engine.dialect.name == "postgresql":
        with target_engine.begin() as connection:
            for schema in SCHEMAS:
                connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    Base.metadata.create_all(target_engine)


def get_session() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
