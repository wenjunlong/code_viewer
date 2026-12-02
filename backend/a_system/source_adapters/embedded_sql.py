from __future__ import annotations

from ..sql_analysis import SqlAnalysis, analyze_postgresql_sql
from . import (
    AdapterResult,
    EvidenceRef,
    FactDraft,
    RelationDraft,
    relation_key,
)


def add_embedded_sql(
    result: AdapterResult,
    *,
    repository_name: str,
    source_key: str,
    source_path: str,
    evidence: EvidenceRef,
    statement_kind: str,
    position: int,
    raw_text: str | None,
) -> str:
    key = f"{source_key}:embedded-sql:{position}"
    dynamic = raw_text is None
    if raw_text is None:
        parsed = SqlAnalysis("dynamic", "unknown", [], [], "Dynamic SQL was left unresolved.")
    else:
        try:
            parsed = analyze_postgresql_sql(raw_text)
        except Exception as exc:
            parsed = SqlAnalysis(
                "unparsed",
                "unknown",
                [],
                [],
                f"Embedded SQL analysis failed: {type(exc).__name__}",
            )
    table_references = [
        {"catalog": table.catalog, "schema": table.schema, "table": table.table}
        for table in parsed.tables
    ]
    result.facts.append(
        FactDraft(
            stable_key=key,
            object_kind="sql_template",
            name=f"embedded SQL {position + 1}",
            qualified_name=f"{source_path}#embedded-sql-{position + 1}",
            attributes={
                "statement_kind": statement_kind,
                "source_path": source_path,
                "dynamic": dynamic,
                "raw_text": raw_text[:50_000] if raw_text is not None else None,
                "raw_text_truncated": raw_text is not None and len(raw_text) > 50_000,
                "sql_parse_status": parsed.status,
                "access_kind": parsed.access_kind,
                "access_kinds": list(parsed.access_kinds),
                "table_references": table_references,
                "column_references": parsed.columns,
                "repository_name": repository_name,
            },
            evidence=evidence,
        )
    )
    result.relations.append(
        RelationDraft(
            relation_key("embedded_sql", source_key, key),
            "contains",
            source_key,
            key,
            None,
            "declared",
            {"source": statement_kind},
            evidence,
        )
    )
    for table_position, table in enumerate(parsed.tables):
        target = ".".join(
            part for part in (table.catalog, table.schema, table.table) if part
        )
        result.relations.append(
            RelationDraft(
                relation_key("sql_table", key, str(table_position), target),
                "sql_table_reference",
                key,
                None,
                target,
                "certain",
                {
                    "dialect": "postgres",
                    "access_kind": parsed.access_kind,
                    "access_kinds": list(parsed.access_kinds),
                    "columns": parsed.columns,
                    "source": statement_kind,
                },
                evidence,
            )
        )
    result.data_accesses += 1
    if parsed.limitation and parsed.limitation not in result.limitations:
        result.limitations.append(parsed.limitation)
    return key
