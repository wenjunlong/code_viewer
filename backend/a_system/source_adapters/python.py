from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..python_analysis import PythonDeclaration, PythonModel, analyze_python
from ..sql_analysis import analyze_postgresql_sql
from . import (
    AdapterResult,
    Capability,
    EvidenceRef,
    FactDraft,
    FlowDraft,
    FlowLinkDraft,
    FlowNodeDraft,
    RelationDraft,
    SourceSpan,
    Tool,
    relation_key,
    stable_component,
)


def _span(value: Any) -> SourceSpan:
    return SourceSpan(
        start_line=value.start_line,
        start_col=value.start_col,
        end_line=value.end_line,
        end_col=value.end_col,
        start_byte=value.start_byte,
        end_byte=value.end_byte,
    )


@dataclass(slots=True)
class _Sql:
    key: str
    evidence: EvidenceRef
    access_kind: str


@dataclass(slots=True)
class _Function:
    name: str
    key: str
    evidence: EvidenceRef
    declaration: PythonDeclaration
    sql: list[_Sql] = field(default_factory=list)
    flow: FlowDraft | None = None


@dataclass(frozen=True, slots=True)
class _Model:
    model: PythonModel
    source_path: str


class PythonFastApiSqlAlchemyAdapter:
    key = "python-fastapi-sqlalchemy"
    suffixes = frozenset({".py"})
    suffix_languages = {".py": "python"}
    capabilities = (
        Capability("python_ast", "Python syntax and conservative calls"),
        Capability("fastapi_routes", "FastAPI routes"),
        Capability("sqlalchemy_declarative", "SQLAlchemy declarative mappings"),
    )
    tools = (
        Tool("python-ast", "python", "Python", 20),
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
        functions: dict[str, list[_Function]] = {}
        models: dict[str, list[_Model]] = {}

        for path, content in files:
            if not path.lower().endswith(".py"):
                continue
            module_name = path[:-3].replace("/", ".")
            if module_name.endswith(".__init__"):
                module_name = module_name[: -len(".__init__")]
            parsed = analyze_python(content, module_name=module_name)
            if parsed.limitation and parsed.limitation not in result.limitations:
                result.limitations.append(parsed.limitation)
            for model in parsed.models:
                evidence = EvidenceRef(path, model.qualified_name, _span(model.span))
                result.facts.append(
                    FactDraft(
                        stable_key=f"{prefix}:sqlalchemy:{model.qualified_name}",
                        object_kind="sql_template",
                        name=model.name,
                        qualified_name=model.qualified_name,
                        attributes={
                            "statement_kind": "orm_mapping",
                            "source_path": path,
                            "dynamic": False,
                            "raw_text": None,
                            "sql_parse_status": "declared",
                            "access_kind": "unknown",
                            "table_references": [
                                {"catalog": None, "schema": model.schema, "table": model.table}
                            ],
                            "column_references": [],
                            "repository_name": repository_name,
                            "python_model": model.qualified_name,
                        },
                        evidence=evidence,
                    )
                )
                models.setdefault(model.name, []).append(_Model(model, path))

            for declaration in parsed.declarations:
                evidence = EvidenceRef(path, declaration.qualified_name, _span(declaration.span))
                key = f"{prefix}:python:{declaration.kind}:{declaration.qualified_name}"
                result.facts.append(
                    FactDraft(
                        stable_key=key,
                        object_kind=f"python_{declaration.kind}",
                        name=declaration.name,
                        qualified_name=declaration.qualified_name,
                        attributes={
                            "signature": declaration.signature,
                            "decorators": declaration.decorators,
                            "route": declaration.route,
                            "source_path": path,
                            "repository_name": repository_name,
                        },
                        evidence=evidence,
                    )
                )
                if declaration.kind not in {"function", "method"}:
                    continue
                record = _Function(declaration.name, key, evidence, declaration)
                functions.setdefault(declaration.name, []).append(record)
                result.data_accesses += len(declaration.orm_usages)
                self._add_embedded_sql(result, record, repository_name, prefix)
                if declaration.route:
                    record.flow = self._route_flow(record)
                    result.flows.append(record.flow)

        self._link(result, functions, models, repository_name)
        return result

    @staticmethod
    def _add_embedded_sql(
        result: AdapterResult,
        record: _Function,
        repository_name: str,
        prefix: str,
    ) -> None:
        declaration = record.declaration
        for position, embedded in enumerate(declaration.sql):
            evidence = EvidenceRef(
                record.evidence.path,
                declaration.qualified_name,
                _span(embedded.span),
            )
            parsed = analyze_postgresql_sql(embedded.raw_text)
            key = f"{prefix}:python-sql:{declaration.qualified_name}:{position}"
            result.facts.append(
                FactDraft(
                    key,
                    "sql_template",
                    f"{declaration.name} SQL {position + 1}",
                    f"{declaration.qualified_name}:sql:{position + 1}",
                    {
                        "statement_kind": "sqlalchemy_text",
                        "source_path": record.evidence.path,
                        "dynamic": False,
                        "raw_text": embedded.raw_text[:50_000],
                        "raw_text_truncated": len(embedded.raw_text) > 50_000,
                        "sql_parse_status": parsed.status,
                        "access_kind": parsed.access_kind,
                        "table_references": [
                            {"catalog": table.catalog, "schema": table.schema, "table": table.table}
                            for table in parsed.tables
                        ],
                        "column_references": parsed.columns,
                        "repository_name": repository_name,
                    },
                    evidence,
                )
            )
            record.sql.append(_Sql(key, evidence, parsed.access_kind))
            result.data_accesses += 1
            if parsed.limitation and parsed.limitation not in result.limitations:
                result.limitations.append(parsed.limitation)
            for table_position, table in enumerate(parsed.tables):
                target = ".".join(
                    part for part in (table.catalog, table.schema, table.table) if part
                )
                attributes = {
                    "dialect": "postgres",
                    "access_kind": parsed.access_kind,
                    "columns": parsed.columns,
                    "source": "sqlalchemy_text",
                }
                result.relations.append(
                    RelationDraft(
                        relation_key("sql_table", key, str(table_position), target),
                        "sql_table_reference",
                        key,
                        None,
                        target,
                        "certain",
                        attributes,
                        evidence,
                    )
                )

    @staticmethod
    def _route_flow(record: _Function) -> FlowDraft:
        route = record.declaration.route or {}
        paths = route.get("paths") or [""]
        routes = [f"/{path.strip('/')}".rstrip("/") or "/" for path in paths]
        method = route.get("method") or "ANY"
        title = f"{method} {', '.join(routes)}"
        return FlowDraft(
            record.key,
            title,
            f"Declared FastAPI route handled by {record.declaration.qualified_name}.",
            "http_route",
            [
                FlowNodeDraft(
                    1,
                    "entry",
                    title,
                    "FastAPI route declaration",
                    0,
                    "declared",
                    [record.evidence],
                )
            ],
            [],
            [record.evidence],
        )

    def _link(
        self,
        result: AdapterResult,
        functions: dict[str, list[_Function]],
        models: dict[str, list[_Model]],
        repository_name: str,
    ) -> None:
        known = {item.relation_key for item in result.relations}

        def add_relation(item: RelationDraft) -> None:
            if item.relation_key not in known:
                result.relations.append(item)
                known.add(item.relation_key)

        for records in functions.values():
            for record in records:
                for position, usage in enumerate(record.declaration.orm_usages):
                    candidates = models.get(usage.model_name, [])
                    if len(candidates) != 1:
                        continue
                    model = candidates[0].model
                    model_source_path = candidates[0].source_path
                    target = ".".join(part for part in (model.schema, model.table) if part)
                    key = (
                        f"{record.key}:orm:{model.qualified_name}:"
                        f"{position}:{usage.access_kind}"
                    )
                    result.facts.append(
                        FactDraft(
                            key,
                            "sql_template",
                            f"{usage.access_kind} {model.name}",
                            f"{record.key}:{usage.access_kind}:{model.name}",
                            {
                                "statement_kind": "sqlalchemy_orm_usage",
                                "source_path": model_source_path,
                                "dynamic": False,
                                "raw_text": None,
                                "sql_parse_status": "declared",
                                "access_kind": usage.access_kind,
                                "table_references": [
                                    {"catalog": None, "schema": model.schema, "table": model.table}
                                ],
                                "column_references": [],
                                "repository_name": repository_name,
                                "python_model": model.qualified_name,
                            },
                            record.evidence,
                        )
                    )
                    attributes = {
                        "dialect": "postgres",
                        "access_kind": usage.access_kind,
                        "columns": [],
                        "source": "sqlalchemy_orm_usage",
                    }
                    add_relation(
                        RelationDraft(
                            relation_key("sql_table", key, "0", target),
                            "sql_table_reference",
                            key,
                            None,
                            target,
                            "possible",
                            attributes,
                            record.evidence,
                        )
                    )
                    record.sql.append(_Sql(key, record.evidence, usage.access_kind))

                for call in record.declaration.calls:
                    candidates = functions.get(call.name, [])
                    if len(candidates) != 1 or candidates[0] is record:
                        continue
                    target = candidates[0]
                    attributes = {
                        "source": "python_ast",
                        "qualified_call": call.qualified_name,
                    }
                    add_relation(
                        RelationDraft(
                            relation_key("python_call", record.key, target.key),
                            "python_call",
                            record.key,
                            target.key,
                            None,
                            "possible",
                            attributes,
                            record.evidence,
                        )
                    )

        for records in functions.values():
            for route in records:
                if route.flow is not None:
                    self._build_flow(route, functions, add_relation)

    @staticmethod
    def _build_flow(
        route: _Function,
        functions: dict[str, list[_Function]],
        add_relation: Callable[[RelationDraft], None],
    ) -> None:
        flow = route.flow
        if flow is None:
            return
        flow.nodes.append(
            FlowNodeDraft(
                2,
                "step",
                route.name,
                "FastAPI handler body",
                1,
                "declared",
                [EvidenceRef(route.evidence.path, route.key, route.evidence.span)],
            )
        )
        flow.links.append(FlowLinkDraft(1, 2, "next", None, "declared"))
        next_node_id = 2
        visited: set[str] = set()

        def walk(record: _Function, parent_node_id: int, certainty: str) -> None:
            nonlocal next_node_id
            if record.key in visited:
                return
            visited.add(record.key)
            for sql in record.sql:
                next_node_id += 1
                flow.nodes.append(
                    FlowNodeDraft(
                        next_node_id,
                        "data_operation",
                        sql.key.rsplit(":", 1)[-1],
                        f"SQLAlchemy {sql.access_kind} operation",
                        next_node_id - 1,
                        certainty,
                        [EvidenceRef(sql.evidence.path, sql.key, sql.evidence.span)],
                        sql_statement_key=sql.key,
                    )
                )
                flow.links.append(
                    FlowLinkDraft(
                        parent_node_id,
                        next_node_id,
                        "data_usage",
                        sql.access_kind,
                        certainty,
                    )
                )
                attributes = {"source": "python_ast", "access_kind": sql.access_kind}
                add_relation(
                    RelationDraft(
                        relation_key("flow_sql_statement", route.key, sql.key),
                        "flow_sql_statement",
                        route.key,
                        sql.key,
                        None,
                        certainty,
                        attributes,
                        sql.evidence,
                    )
                )
            for call in record.declaration.calls:
                candidates = functions.get(call.name, [])
                if len(candidates) != 1 or candidates[0] is record:
                    continue
                target = candidates[0]
                if target.key in visited:
                    continue
                next_node_id += 1
                call_node_id = next_node_id
                flow.nodes.append(
                    FlowNodeDraft(
                        call_node_id,
                        "step",
                        target.name,
                        "Uniquely named Python call; import binding is not verified",
                        call_node_id - 1,
                        "possible",
                        [EvidenceRef(target.evidence.path, target.key, target.evidence.span)],
                    )
                )
                flow.links.append(
                    FlowLinkDraft(
                        parent_node_id,
                        call_node_id,
                        "call",
                        call.qualified_name,
                        "possible",
                    )
                )
                walk(target, call_node_id, "possible")

        walk(route, 2, "declared")


PYTHON_ADAPTER = PythonFastApiSqlAlchemyAdapter()
