from __future__ import annotations

from pathlib import PurePosixPath

from ..sql_analysis import SqlAnalysis, analyze_postgresql_sql
from . import (
    AdapterResult,
    Capability,
    EvidenceRef,
    FactDraft,
    RelationDraft,
    SourceSpan,
    Tool,
    relation_key,
    stable_component,
)

SQL_SUFFIXES = frozenset({".sql"})
_TEMPLATE_MARKERS = ("#{", "${", "{{", "{%")


def _file_span(content: bytes) -> SourceSpan:
    lines = content.split(b"\n")
    return SourceSpan(
        start_line=1,
        start_col=1,
        end_line=len(lines),
        end_col=len(lines[-1]) + 1,
        start_byte=0,
        end_byte=len(content),
    )


def _has_sql_statement(raw_text: str) -> bool:
    try:
        from sqlglot import Tokenizer, TokenType
    except ImportError:
        return bool(raw_text.strip())
    try:
        tokens = Tokenizer(dialect="postgres").tokenize(raw_text)
    except Exception:
        return bool(raw_text.strip())
    return any(token.token_type is not TokenType.SEMICOLON for token in tokens)


class SqlSourceAdapter:
    key = "postgresql-sql"
    suffixes = SQL_SUFFIXES
    suffix_languages = {".sql": "sql"}
    capabilities = (
        Capability("postgresql_sql", "PostgreSQL files and table references"),
    )
    tools = (
        Tool("sqlglot", "package:sqlglot", "SQL parse", 40),
    )

    def analyze(
        self,
        *,
        repository_name: str,
        files: tuple[tuple[str, bytes], ...],
    ) -> AdapterResult:
        result = AdapterResult()
        prefix = f"repo:{stable_component(repository_name)}"

        for path, content in files:
            if PurePosixPath(path).suffix.lower() not in self.suffixes:
                continue

            invalid_utf8 = False
            try:
                raw_text = content.decode("utf-8")
            except UnicodeDecodeError:
                raw_text = content.decode("utf-8", errors="replace")
                invalid_utf8 = True

            evidence = EvidenceRef(path, path, _file_span(content))
            source_file_key = f"{prefix}:file:{path}"
            sql_file_key = f"{prefix}:sql-file:{stable_component(path)}"
            template_key = f"{prefix}:sql:{stable_component(path)}"
            file_name = PurePosixPath(path).name
            dynamic = any(marker in raw_text for marker in _TEMPLATE_MARKERS)
            has_statement = _has_sql_statement(raw_text)
            if has_statement:
                try:
                    parsed = analyze_postgresql_sql(raw_text)
                except Exception as exc:
                    parsed = SqlAnalysis(
                        "unparsed",
                        "unknown",
                        [],
                        [],
                        f"PostgreSQL SQL analysis failed: {type(exc).__name__}",
                    )
            else:
                parsed = SqlAnalysis(
                    "unparsed",
                    "unknown",
                    [],
                    [],
                    "SQL file contains no statements.",
                )
            parse_status = parsed.status
            if parsed.status == "complete" and (dynamic or invalid_utf8):
                parse_status = "partial"

            table_references = [
                {"catalog": table.catalog, "schema": table.schema, "table": table.table}
                for table in parsed.tables
            ]
            result.facts.extend(
                (
                    FactDraft(
                        stable_key=sql_file_key,
                        object_kind="sql_file",
                        name=file_name,
                        qualified_name=path,
                        attributes={
                            "dialect": "postgres",
                            "source_path": path,
                            "repository_name": repository_name,
                            "size_bytes": len(content),
                            "sql_parse_status": parse_status,
                        },
                        evidence=evidence,
                    ),
                    FactDraft(
                        stable_key=template_key,
                        object_kind="sql_template",
                        name=f"{file_name} SQL",
                        qualified_name=f"{path}#sql",
                        attributes={
                            "statement_kind": "sql_file",
                            "source_path": path,
                            "dynamic": dynamic,
                            "raw_text": raw_text[:50_000],
                            "raw_text_truncated": len(raw_text) > 50_000,
                            "sql_parse_status": parse_status,
                            "access_kind": parsed.access_kind,
                            "access_kinds": list(parsed.access_kinds),
                            "table_references": table_references,
                            "column_references": parsed.columns,
                            "repository_name": repository_name,
                        },
                        evidence=evidence,
                    ),
                )
            )
            result.relations.extend(
                (
                    RelationDraft(
                        relation_key("declares", source_file_key, sql_file_key),
                        "declares",
                        source_file_key,
                        sql_file_key,
                        None,
                        "declared",
                        {"source": "sql_file"},
                        evidence,
                    ),
                    RelationDraft(
                        relation_key("declares", sql_file_key, template_key),
                        "declares",
                        sql_file_key,
                        template_key,
                        None,
                        "declared",
                        {"source": "sql_file"},
                        evidence,
                    ),
                )
            )

            for position, table in enumerate(parsed.tables):
                target = ".".join(
                    part for part in (table.catalog, table.schema, table.table) if part
                )
                result.relations.append(
                    RelationDraft(
                        relation_key("sql_table", template_key, str(position), target),
                        "sql_table_reference",
                        template_key,
                        None,
                        target,
                        "certain",
                        {
                            "dialect": "postgres",
                            "access_kind": parsed.access_kind,
                            "access_kinds": list(parsed.access_kinds),
                            "columns": parsed.columns,
                            "source": "sql_file",
                        },
                        evidence,
                    )
                )

            if has_statement:
                result.data_accesses += 1
            if invalid_utf8:
                result.limitations.append(
                    f"SQL source {path} is not valid UTF-8; replacement characters were retained."
                )
            if parsed.limitation:
                result.limitations.append(f"{path}: {parsed.limitation}")

        return result


SQL_ADAPTER = SqlSourceAdapter()
