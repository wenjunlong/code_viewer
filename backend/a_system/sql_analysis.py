from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SqlReference:
    catalog: str | None
    schema: str | None
    table: str


@dataclass(frozen=True, slots=True)
class SqlAnalysis:
    status: str
    access_kind: str
    tables: list[SqlReference]
    columns: list[str]
    limitation: str | None = None
    access_kinds: tuple[str, ...] = ()


def analyze_postgresql_sql(sql: str) -> SqlAnalysis:
    try:
        import sqlglot
        from sqlglot import expressions as exp
    except ImportError:
        return SqlAnalysis(
            "not_available",
            "unknown",
            [],
            [],
            "SQLGlot is not installed; SQL table and field relations were not generated.",
        )
    normalized = re.sub(r"#\{[^}]+\}", "NULL", sql)
    normalized = re.sub(r"\$\{[^}]+\}", "__DYNAMIC_IDENTIFIER__", normalized)
    try:
        statements = [
            statement
            for statement in sqlglot.parse(normalized, read="postgres")
            if statement is not None
        ]
    except sqlglot.errors.ParseError as exc:
        return SqlAnalysis("unparsed", "unknown", [], [], f"PostgreSQL SQL parse failed: {exc}")
    except Exception as exc:
        return SqlAnalysis(
            "unparsed",
            "unknown",
            [],
            [],
            f"PostgreSQL SQL parser failed: {type(exc).__name__}",
        )
    if not statements:
        return SqlAnalysis("unparsed", "unknown", [], [], "SQL template is empty")
    table_refs: dict[tuple[str | None, str | None, str], SqlReference] = {}
    columns: set[str] = set()
    access: set[str] = set()
    try:
        for statement in statements:
            if isinstance(statement, exp.Select):
                access.add("read")
            elif isinstance(statement, exp.Insert):
                access.add("insert")
            elif isinstance(statement, exp.Update):
                access.add("update")
            elif isinstance(statement, exp.Delete):
                access.add("delete")
            else:
                access.add("unknown")
            for table in statement.find_all(exp.Table):
                if table.name == "__DYNAMIC_IDENTIFIER__":
                    continue
                key = (table.catalog or None, table.db or None, table.name)
                table_refs[key] = SqlReference(*key)
            for column in statement.find_all(exp.Column):
                columns.add(column.sql(dialect="postgres"))
    except Exception as exc:
        return SqlAnalysis(
            "unparsed",
            "unknown",
            [],
            [],
            f"PostgreSQL SQL analysis failed: {type(exc).__name__}",
        )
    access_kind = next(iter(access)) if len(access) == 1 else "unknown"
    return SqlAnalysis(
        "complete",
        access_kind,
        list(table_refs.values()),
        sorted(columns),
        "Dynamic identifiers were left unresolved."
        if "__DYNAMIC_IDENTIFIER__" in normalized
        else None,
        tuple(sorted(access)),
    )
