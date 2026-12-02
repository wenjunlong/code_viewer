from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import URL, create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from .errors import AppError
from .models import DatabaseConnection
from .network_security import resolve_allowed_host
from .secrets import resolve_database_credential

PROGRAM_SQL = text(
    """
    SELECT
        p.oid,
        p.proname AS name,
        CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END AS kind,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_get_function_arguments(p.oid) AS arguments,
        pg_get_function_result(p.oid) AS result,
        CASE
            WHEN pg_catalog.has_function_privilege(p.oid, 'EXECUTE')
            THEN pg_get_functiondef(p.oid)
            ELSE NULL
        END AS definition
    FROM pg_catalog.pg_proc AS p
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE n.nspname = :schema AND p.prokind IN ('f', 'p')
    ORDER BY p.proname, pg_get_function_identity_arguments(p.oid)
    """
)

TRIGGER_SQL = text(
    """
    SELECT
        t.oid,
        t.tgname AS name,
        c.relname AS table_name,
        t.tgenabled AS enabled,
        pg_get_triggerdef(t.oid, true) AS definition
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = :schema AND NOT t.tgisinternal
    ORDER BY c.relname, t.tgname
    """
)

MATERIALIZED_VIEW_SQL = text(
    """
    SELECT
        c.oid,
        c.relname AS name,
        pg_get_viewdef(c.oid, true) AS definition
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = :schema AND c.relkind = 'm'
    ORDER BY c.relname
    """
)


@dataclass(frozen=True, slots=True)
class ScopeResult:
    schema: str
    visible: bool
    complete: bool
    object_counts: dict[str, int]
    limitation: str | None = None


@dataclass(frozen=True, slots=True)
class MetadataCapture:
    database_version: str
    status: str
    scopes: list[dict[str, Any]]
    objects: list[dict[str, Any]]
    limitations: list[str]

    def raw_bytes(self) -> bytes:
        return json.dumps(
            asdict(self), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()


def _target_engine(connection: DatabaseConnection, allowed_networks: list[str]):
    allowed_addresses = resolve_allowed_host(connection.host, connection.port, allowed_networks)
    credential = resolve_database_credential(connection.credential_ref)
    url = URL.create(
        "postgresql+psycopg",
        username=credential.username,
        password=credential.password,
        host=connection.host,
        port=connection.port,
        database=connection.database_name,
        query={
            "connect_timeout": "5",
            "application_name": "a-system-metadata-capture",
            "hostaddr": allowed_addresses[0],
        },
    )
    return create_engine(url, pool_pre_ping=True)


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


def _by_name(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda item: str(item.get("name") or ""))


def _catalog_rows(db, statement, schema: str) -> list[dict[str, Any]]:  # type: ignore[no-untyped-def]
    with db.begin_nested():
        return [_plain(dict(row)) for row in db.execute(statement, {"schema": schema}).mappings()]


def _catalog_identity(
    items: list[dict[str, Any]], fields: tuple[str, ...]
) -> list[tuple[Any, ...]]:
    return sorted(tuple(item.get(field) for field in fields) for item in items)


def capture_postgresql_metadata(
    connection: DatabaseConnection, allowed_networks: list[str]
) -> MetadataCapture:
    target = _target_engine(connection, allowed_networks)
    objects: list[dict[str, Any]] = []
    scopes: list[dict[str, Any]] = []
    limitations: list[str] = []
    changed_during_capture = False
    try:
        with target.connect() as db:
            version = str(db.execute(text("SELECT current_setting('server_version')")).scalar_one())
            inspector = inspect(db)
            visible = set(inspector.get_schema_names())
            for schema in connection.allowed_schemas:
                if schema not in visible:
                    scopes.append(
                        {
                            "schema": schema,
                            "visible": False,
                            "complete": False,
                            "counts": {},
                            "failure_reason": "schema_not_visible",
                        }
                    )
                    limitations.append(f"Schema {schema} is not visible to the capture account.")
                    continue
                schema_complete = True
                schema_objects = 0
                program_complete = True
                trigger_complete = True
                materialized_complete = True
                try:
                    with db.begin_nested():
                        table_names = sorted(inspector.get_table_names(schema=schema))
                        view_names = sorted(inspector.get_view_names(schema=schema))
                except SQLAlchemyError:
                    scopes.append(
                        {
                            "schema": schema,
                            "visible": True,
                            "complete": False,
                            "counts": {},
                            "failure_reason": "object_enumeration_failed",
                        }
                    )
                    limitations.append(f"Objects in schema {schema} could not be enumerated.")
                    continue
                try:
                    materialized_rows = _catalog_rows(db, MATERIALIZED_VIEW_SQL, schema)
                except SQLAlchemyError:
                    materialized_rows = []
                    materialized_complete = False
                    schema_complete = False
                    limitations.append(f"Materialized views in schema {schema} could not be read.")
                try:
                    program_rows = _catalog_rows(db, PROGRAM_SQL, schema)
                except SQLAlchemyError:
                    program_rows = []
                    program_complete = False
                    schema_complete = False
                    limitations.append(
                        f"Functions and procedures in schema {schema} could not be read."
                    )
                try:
                    trigger_rows = _catalog_rows(db, TRIGGER_SQL, schema)
                except SQLAlchemyError:
                    trigger_rows = []
                    trigger_complete = False
                    schema_complete = False
                    limitations.append(f"Triggers in schema {schema} could not be read.")

                materialized_by_name = {str(item["name"]): item for item in materialized_rows}
                object_groups = (
                    ("table", table_names),
                    ("view", view_names),
                    ("materialized_view", sorted(materialized_by_name)),
                )
                for kind, names in object_groups:
                    for name in names:
                        item: dict[str, Any] = {
                            "kind": kind,
                            "schema": schema,
                            "name": name,
                            "qualified_name": f"{schema}.{name}",
                            "definition_status": "complete",
                        }
                        try:
                            with db.begin_nested():
                                item["columns"] = _plain(inspector.get_columns(name, schema=schema))
                                if kind == "table":
                                    item["primary_key"] = _plain(
                                        inspector.get_pk_constraint(name, schema=schema)
                                    )
                                    item["foreign_keys"] = _plain(
                                        _by_name(inspector.get_foreign_keys(name, schema=schema))
                                    )
                                    item["unique_constraints"] = _plain(
                                        _by_name(
                                            inspector.get_unique_constraints(name, schema=schema)
                                        )
                                    )
                                    item["check_constraints"] = _plain(
                                        _by_name(
                                            inspector.get_check_constraints(name, schema=schema)
                                        )
                                    )
                                    item["indexes"] = _plain(
                                        _by_name(inspector.get_indexes(name, schema=schema))
                                    )
                                elif kind == "view":
                                    item["definition"] = inspector.get_view_definition(
                                        name, schema=schema
                                    )
                                else:
                                    item["definition"] = materialized_by_name[name].get(
                                        "definition"
                                    )
                                    if not item["definition"]:
                                        item["definition_status"] = "unavailable"
                                        schema_complete = False
                                        limitations.append(
                                            f"Definition for materialized view "
                                            f"{schema}.{name} is unavailable."
                                        )
                        except (SQLAlchemyError, NotImplementedError):
                            item["definition_status"] = "partial"
                            item["failure_reason"] = "object_metadata_failed"
                            schema_complete = False
                            limitations.append(f"Metadata for {schema}.{name} is partial.")
                        objects.append(item)
                        schema_objects += 1
                for program in program_rows:
                    identity_arguments = str(program.get("identity_arguments") or "")
                    qualified_name = f"{schema}.{program['name']}({identity_arguments})"
                    if not program.get("definition"):
                        schema_complete = False
                        limitations.append(f"Definition for {qualified_name} is unavailable.")
                    objects.append(
                        {
                            "kind": program["kind"],
                            "schema": schema,
                            "name": program["name"],
                            "qualified_name": qualified_name,
                            "definition_status": (
                                "complete" if program.get("definition") else "unavailable"
                            ),
                            "identity_arguments": identity_arguments,
                            "arguments": program.get("arguments"),
                            "result": program.get("result"),
                            "definition": program.get("definition"),
                        }
                    )
                    schema_objects += 1
                for trigger in trigger_rows:
                    qualified_name = f"{schema}.{trigger['table_name']}.{trigger['name']}"
                    if not trigger.get("definition"):
                        schema_complete = False
                        limitations.append(
                            f"Definition for trigger {qualified_name} is unavailable."
                        )
                    objects.append(
                        {
                            "kind": "trigger",
                            "schema": schema,
                            "name": trigger["name"],
                            "qualified_name": qualified_name,
                            "definition_status": (
                                "complete" if trigger.get("definition") else "unavailable"
                            ),
                            "table_name": trigger["table_name"],
                            "enabled": trigger.get("enabled"),
                            "definition": trigger.get("definition"),
                        }
                    )
                    schema_objects += 1
                failure_reason = None if schema_complete else "object_metadata_failed"
                try:
                    with db.begin_nested():
                        final_tables = sorted(inspector.get_table_names(schema=schema))
                        final_views = sorted(inspector.get_view_names(schema=schema))
                    final_materialized = (
                        _catalog_rows(db, MATERIALIZED_VIEW_SQL, schema)
                        if materialized_complete
                        else []
                    )
                    final_programs = (
                        _catalog_rows(db, PROGRAM_SQL, schema) if program_complete else []
                    )
                    final_triggers = (
                        _catalog_rows(db, TRIGGER_SQL, schema) if trigger_complete else []
                    )
                    catalogs_changed = any(
                        (
                            final_tables != table_names,
                            final_views != view_names,
                            _catalog_identity(final_materialized, ("name",))
                            != _catalog_identity(materialized_rows, ("name",)),
                            _catalog_identity(
                                final_programs, ("kind", "name", "identity_arguments")
                            )
                            != _catalog_identity(
                                program_rows, ("kind", "name", "identity_arguments")
                            ),
                            _catalog_identity(final_triggers, ("table_name", "name"))
                            != _catalog_identity(trigger_rows, ("table_name", "name")),
                        )
                    )
                    if catalogs_changed:
                        schema_complete = False
                        changed_during_capture = True
                        failure_reason = "changed_during_capture"
                        limitations.append(
                            f"Objects in schema {schema} changed during metadata capture."
                        )
                except SQLAlchemyError:
                    schema_complete = False
                    failure_reason = "final_enumeration_failed"
                    limitations.append(
                        f"Schema {schema} could not be rechecked after metadata capture."
                    )
                scopes.append(
                    {
                        "schema": schema,
                        "visible": True,
                        "complete": schema_complete,
                        "counts": {
                            "tables": len(table_names),
                            "views": len(view_names),
                            "materialized_views": len(materialized_rows),
                            "functions": sum(item["kind"] == "function" for item in program_rows),
                            "procedures": sum(item["kind"] == "procedure" for item in program_rows),
                            "triggers": len(trigger_rows),
                            "objects": schema_objects,
                        },
                        "failure_reason": failure_reason,
                    }
                )
    except SQLAlchemyError as exc:
        raise AppError(
            422,
            "database_capture_failed",
            "Database metadata capture failed",
            "Authentication, TLS, network, or database selection failed",
        ) from exc
    finally:
        target.dispose()
    status = (
        "changed_during_capture"
        if changed_during_capture
        else "complete"
        if all(scope["complete"] for scope in scopes)
        else "partial"
    )
    return MetadataCapture(version, status, scopes, objects, limitations)


def test_postgresql_connection(
    connection: DatabaseConnection, allowed_networks: list[str]
) -> dict[str, object]:
    target = _target_engine(connection, allowed_networks)
    scopes: list[ScopeResult] = []
    try:
        with target.connect() as db:
            version = db.execute(text("SELECT current_setting('server_version')")).scalar_one()
            inspector = inspect(db)
            visible_schemas = set(inspector.get_schema_names())
            for schema in connection.allowed_schemas:
                if schema not in visible_schemas:
                    scopes.append(ScopeResult(schema, False, False, {}, "schema_not_visible"))
                    continue
                try:
                    scopes.append(
                        ScopeResult(
                            schema,
                            True,
                            True,
                            {
                                "tables": len(inspector.get_table_names(schema=schema)),
                                "views": len(inspector.get_view_names(schema=schema)),
                            },
                        )
                    )
                except SQLAlchemyError:
                    scopes.append(ScopeResult(schema, True, False, {}, "metadata_query_failed"))
    except SQLAlchemyError as exc:
        raise AppError(
            422,
            "database_connection_failed",
            "Database connection failed",
            "Authentication, TLS, network, or database selection failed",
        ) from exc
    finally:
        target.dispose()
    return {
        "reachable": True,
        "authenticated": True,
        "database_version": version,
        "scopes": [asdict(item) for item in scopes],
    }
