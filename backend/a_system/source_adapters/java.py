from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from ..java_analysis import JavaCall, JavaControl, analyze_java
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


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


_JAVA_STRING = r'"(?:\\.|[^"\\\r\n])*"'


def _decode_java_string(token: str) -> str | None:
    value = token[1:-1]
    decoded: list[str] = []
    position = 0
    escapes = {
        "b": "\b",
        "t": "\t",
        "n": "\n",
        "f": "\f",
        "r": "\r",
        '"': '"',
        "'": "'",
        "\\": "\\",
    }
    while position < len(value):
        character = value[position]
        if character != "\\":
            decoded.append(character)
            position += 1
            continue
        position += 1
        if position >= len(value):
            return None
        escape = value[position]
        if escape in escapes:
            decoded.append(escapes[escape])
            position += 1
            continue
        if escape == "u":
            while position < len(value) and value[position] == "u":
                position += 1
            codepoint = value[position : position + 4]
            if len(codepoint) != 4 or not all(
                item in "0123456789abcdefABCDEF" for item in codepoint
            ):
                return None
            decoded.append(chr(int(codepoint, 16)))
            position += 4
            continue
        if escape in "01234567":
            width = 3 if escape in "0123" else 2
            match = re.match(rf"[0-7]{{1,{width}}}", value[position:])
            if match is None:
                return None
            decoded.append(chr(int(match.group(0), 8)))
            position += len(match.group(0))
            continue
        return None
    return "".join(decoded)


def _mybatis_annotation_sql(
    annotations: list[str], imports: set[str]
) -> tuple[tuple[str, str] | None, bool]:
    for annotation in annotations:
        match = re.fullmatch(
            r"@([\w$.]+)\s*\((.*)\)\s*",
            annotation,
            flags=re.DOTALL,
        )
        if match is None:
            continue
        annotation_name = match.group(1)
        short_name = annotation_name.rsplit(".", 1)[-1]
        if short_name not in {"Select", "Insert", "Update", "Delete"}:
            continue
        if "." in annotation_name:
            if annotation_name != f"org.apache.ibatis.annotations.{short_name}":
                continue
        elif (
            "org.apache.ibatis.annotations.*" not in imports
            and f"org.apache.ibatis.annotations.{short_name}" not in imports
        ):
            continue
        statement_kind = short_name.lower()
        value = match.group(2).strip()
        named = re.fullmatch(r"value\s*=\s*(.*)", value, flags=re.DOTALL)
        if named is not None:
            value = named.group(1).strip()
        if value.startswith("{") and value.endswith("}"):
            value = value[1:-1].strip()
        if re.fullmatch(rf"{_JAVA_STRING}(?:\s*,\s*{_JAVA_STRING})*", value) is None:
            return None, True
        parts = [_decode_java_string(item.group(0)) for item in re.finditer(_JAVA_STRING, value)]
        if not parts or any(item is None for item in parts):
            return None, True
        return (statement_kind, " ".join(item for item in parts if item is not None)), False
    return None, False


@dataclass(slots=True)
class _Method:
    owner: str
    name: str
    key: str
    evidence: EvidenceRef
    calls: list[JavaCall]
    controls: list[JavaControl]
    parameter_count: int
    owner_kind: str
    flow: FlowDraft | None = None


@dataclass(frozen=True, slots=True)
class _Statement:
    key: str
    evidence: EvidenceRef
    qualified_name: str
    access_kind: str


class JavaSpringMyBatisAdapter:
    key = "java-spring-mybatis"
    suffixes = frozenset({".java", ".xml"})
    suffix_languages = {".java": "java", ".xml": "xml"}
    capabilities = (
        Capability("mybatis_xml", "MyBatis XML and annotations"),
        Capability("java_syntax", "Java syntax and declared calls"),
    )
    tools = (
        Tool(
            "tree-sitter-java",
            "package:tree-sitter-java",
            "Tree-sitter",
            10,
            ("package:tree-sitter",),
        ),
        Tool("mybatis-xml", "application", order=30),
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
        methods: dict[tuple[str, str], list[_Method]] = {}
        field_types: dict[str, dict[str, str]] = {}
        type_kinds: dict[str, str] = {}
        statements: dict[tuple[str, str], _Statement] = {}

        def add_statement(
            *,
            namespace: str,
            statement_id: str,
            statement_kind: str,
            raw_text: str,
            dynamic: bool,
            source_path: str,
            source_key: str,
            source_kind: str,
            evidence: EvidenceRef,
        ) -> None:
            lookup_key = (namespace, statement_id)
            qualified_name = f"{namespace}.{statement_id}"
            if lookup_key in statements:
                result.limitations.append(
                    f"Multiple MyBatis statements declare {qualified_name}; the first "
                    "declaration was retained."
                )
                return
            key = f"{prefix}:mybatis:{qualified_name}"
            sql = analyze_postgresql_sql(raw_text)
            result.facts.append(
                FactDraft(
                    stable_key=key,
                    object_kind="sql_template",
                    name=statement_id,
                    qualified_name=qualified_name,
                    attributes={
                        "statement_kind": statement_kind,
                        "namespace": namespace,
                        "source_path": source_path,
                        "dynamic": dynamic,
                        "raw_text": raw_text[:50_000],
                        "raw_text_truncated": len(raw_text) > 50_000,
                        "sql_parse_status": sql.status,
                        "access_kind": sql.access_kind,
                        "access_kinds": list(sql.access_kinds),
                        "table_references": [
                            {
                                "catalog": item.catalog,
                                "schema": item.schema,
                                "table": item.table,
                            }
                            for item in sql.tables
                        ],
                        "column_references": sql.columns,
                        "repository_name": repository_name,
                    },
                    evidence=evidence,
                )
            )
            statements[lookup_key] = _Statement(
                key, evidence, qualified_name, sql.access_kind
            )
            result.relations.append(
                RelationDraft(
                    relation_key("declares", source_key, key),
                    "declares",
                    source_key,
                    key,
                    None,
                    "declared",
                    {"source": source_kind},
                    evidence,
                )
            )
            result.data_accesses += 1
            if sql.limitation and sql.limitation not in result.limitations:
                result.limitations.append(sql.limitation)
            for position, table in enumerate(sql.tables):
                target = ".".join(
                    part for part in (table.catalog, table.schema, table.table) if part
                )
                result.relations.append(
                    RelationDraft(
                        relation_key("sql_table", key, str(position), target),
                        "sql_table_reference",
                        key,
                        None,
                        target,
                        "certain",
                        {
                            "dialect": "postgres",
                            "access_kind": sql.access_kind,
                            "access_kinds": list(sql.access_kinds),
                            "columns": sql.columns,
                            "source": source_kind,
                        },
                        evidence,
                    )
                )

        java_files = [(path, content) for path, content in files if path.lower().endswith(".java")]
        parsed_java: list[tuple[str, bytes, Any]] = []
        for path, content in java_files:
            parsed = analyze_java(content)
            parsed_java.append((path, content, parsed))
            for owner, fields in parsed.field_types.items():
                field_types.setdefault(owner, {}).update(fields)
            for declaration in parsed.declarations:
                if declaration.kind in {"class", "interface", "record", "enum"}:
                    type_kinds[declaration.qualified_name] = declaration.kind
            if parsed.limitation and parsed.limitation not in result.limitations:
                result.limitations.append(parsed.limitation)

        for path, _content, parsed in parsed_java:
            class_routes = {
                item.qualified_name: item.route
                for item in parsed.declarations
                if item.kind in {"class", "interface", "record", "enum"} and item.route
            }
            for declaration in parsed.declarations:
                evidence = EvidenceRef(path, declaration.qualified_name, _span(declaration.span))
                key = f"{prefix}:java:{declaration.kind}:{declaration.qualified_name}"
                result.facts.append(
                    FactDraft(
                        stable_key=key,
                        object_kind=f"java_{declaration.kind}",
                        name=declaration.name,
                        qualified_name=declaration.qualified_name,
                        attributes={
                            "signature": declaration.signature,
                            "annotations": declaration.annotations,
                            "route": declaration.route,
                            "source_path": path,
                            "repository_name": repository_name,
                        },
                        evidence=evidence,
                    )
                )
                method_record: _Method | None = None
                if declaration.kind == "method":
                    owner = declaration.qualified_name.split("#", 1)[0]
                    method_record = _Method(
                        owner=owner,
                        name=declaration.name,
                        key=key,
                        evidence=evidence,
                        calls=declaration.calls,
                        controls=declaration.controls,
                        parameter_count=declaration.parameter_count,
                        owner_kind=type_kinds.get(owner, "class"),
                    )
                    methods.setdefault((owner, declaration.name), []).append(method_record)
                    embedded, unsupported_annotation = _mybatis_annotation_sql(
                        declaration.annotations, parsed.imports
                    )
                    if embedded is not None:
                        statement_kind, raw_text = embedded
                        add_statement(
                            namespace=owner,
                            statement_id=declaration.name,
                            statement_kind=statement_kind,
                            raw_text=raw_text,
                            dynamic=False,
                            source_path=path,
                            source_key=key,
                            source_kind="mybatis_annotation",
                            evidence=evidence,
                        )
                    elif unsupported_annotation:
                        result.limitations.append(
                            f"MyBatis annotation SQL for {declaration.qualified_name} is not "
                            "a static Java string or string array and was left unresolved."
                        )
                if declaration.kind != "method" or not declaration.route or method_record is None:
                    continue
                owner = declaration.qualified_name.split("#", 1)[0]
                class_route = class_routes.get(owner) or {"paths": []}
                base_paths = class_route.get("paths") or [""]
                method_paths = declaration.route.get("paths") or [""]
                routes = [
                    f"/{base.strip('/')}/{method_path.strip('/')}".replace("//", "/").rstrip("/")
                    or "/"
                    for base in base_paths
                    for method_path in method_paths
                ]
                method = declaration.route.get("method") or "ANY"
                title = f"{method} {', '.join(routes)}"
                flow = FlowDraft(
                    entry_fact_key=key,
                    title=title,
                    summary=f"Declared Spring route handled by {declaration.qualified_name}.",
                    entry_kind="http_route",
                    nodes=[
                        FlowNodeDraft(
                            id=1,
                            kind="entry",
                            title=title,
                            summary="Spring route declaration",
                            order=0,
                            certainty="declared",
                            evidence=[evidence],
                        ),
                        FlowNodeDraft(
                            id=2,
                            kind="step",
                            title=declaration.name,
                            summary="Handler method body; deeper calls require JDT/Joern binding.",
                            order=1,
                            certainty="declared",
                            evidence=[evidence],
                        ),
                    ],
                    links=[FlowLinkDraft(1, 2, "next", None, "declared")],
                    evidence=[evidence],
                )
                result.flows.append(flow)
                method_record.flow = flow

        for path, content in files:
            if not path.lower().endswith(".xml"):
                continue
            try:
                root = ET.fromstring(content)
            except (ET.ParseError, UnicodeDecodeError):
                continue
            if _xml_local_name(root.tag) != "mapper" or not root.attrib.get("namespace"):
                continue
            namespace = root.attrib["namespace"]
            file_key = f"{prefix}:file:{path}"
            evidence = EvidenceRef(path, path)
            for child in root:
                statement_kind = _xml_local_name(child.tag)
                statement_id = child.attrib.get("id")
                if (
                    statement_kind not in {"select", "insert", "update", "delete"}
                    or not statement_id
                ):
                    continue
                raw_text = " ".join("".join(child.itertext()).split())
                add_statement(
                    namespace=namespace,
                    statement_id=statement_id,
                    statement_kind=statement_kind,
                    raw_text=raw_text,
                    dynamic=any(
                        _xml_local_name(node.tag)
                        in {"if", "foreach", "choose", "where", "set"}
                        for node in child.iter()
                    ),
                    source_path=path,
                    source_key=file_key,
                    source_kind="mybatis_xml",
                    evidence=evidence,
                )

        self._link(result, methods, field_types, statements)
        return result

    def _link(
        self,
        result: AdapterResult,
        methods: dict[tuple[str, str], list[_Method]],
        field_types: dict[str, dict[str, str]],
        statements: dict[tuple[str, str], _Statement],
    ) -> None:
        known = {item.relation_key for item in result.relations}

        def add_relation(item: RelationDraft) -> None:
            if item.relation_key not in known:
                result.relations.append(item)
                known.add(item.relation_key)

        for records in methods.values():
            for current in records:
                for call in current.calls:
                    target_owner = self._target_owner(current.owner, call.receiver, field_types)
                    if target_owner is None:
                        continue
                    sql_record = statements.get((target_owner, call.method))
                    if sql_record is None:
                        continue
                    attributes = {
                        "receiver": call.receiver,
                        "method": call.method,
                        "argument_count": call.argument_count,
                    }
                    add_relation(
                        RelationDraft(
                            relation_key("java_sql_call", current.key, sql_record.key),
                            "java_sql_call",
                            current.key,
                            sql_record.key,
                            None,
                            "certain",
                            attributes,
                            current.evidence,
                        )
                    )

        for records in methods.values():
            for route in records:
                if route.flow is None:
                    continue
                queue = [route]
                visited: set[str] = set()
                linked_statements: set[str] = set()
                method_nodes = {route.key: 2}
                control_nodes: set[str] = set()
                while queue and len(visited) < 100:
                    current = queue.pop(0)
                    if current.key in visited:
                        continue
                    visited.add(current.key)
                    current_node_id = method_nodes.get(current.key, 2)
                    if current.key not in control_nodes:
                        control_nodes.add(current.key)
                        for control in current.controls:
                            node_id = len(route.flow.nodes) + 1
                            route.flow.nodes.append(
                                FlowNodeDraft(
                                    node_id,
                                    "error" if control.kind == "exception" else "condition",
                                    control.expression or control.kind,
                                    f"Declared Java {control.kind}",
                                    node_id - 1,
                                    "declared",
                                    [current.evidence],
                                )
                            )
                            route.flow.links.append(
                                FlowLinkDraft(
                                    current_node_id,
                                    node_id,
                                    (
                                        "error"
                                        if control.kind == "exception"
                                        else "loop"
                                        if control.kind == "loop"
                                        else "condition"
                                    ),
                                    control.expression or None,
                                    "declared",
                                )
                            )
                    for call in current.calls:
                        target_owner = self._target_owner(current.owner, call.receiver, field_types)
                        if target_owner is None:
                            continue
                        sql_record = statements.get((target_owner, call.method))
                        candidates = [
                            candidate
                            for candidate in methods.get((target_owner, call.method), [])
                            if candidate.parameter_count == call.argument_count
                        ]
                        if len(candidates) == 1 and sql_record is None:
                            target = candidates[0]
                            certainty = (
                                "declared" if target.owner_kind == "interface" else "certain"
                            )
                            attributes = {
                                "receiver": call.receiver,
                                "method": call.method,
                                "argument_count": call.argument_count,
                            }
                            add_relation(
                                RelationDraft(
                                    relation_key("java_call", current.key, target.key),
                                    "java_call",
                                    current.key,
                                    target.key,
                                    None,
                                    certainty,
                                    attributes,
                                    current.evidence,
                                )
                            )
                            if target.key not in method_nodes:
                                node_id = len(route.flow.nodes) + 1
                                method_nodes[target.key] = node_id
                                route.flow.nodes.append(
                                    FlowNodeDraft(
                                        node_id,
                                        "step",
                                        f"{target.owner}#{target.name}",
                                        f"Resolved call to {target.owner}#{target.name}",
                                        node_id - 1,
                                        certainty,
                                        [target.evidence],
                                    )
                                )
                                route.flow.links.append(
                                    FlowLinkDraft(
                                        current_node_id,
                                        node_id,
                                        "call",
                                        call.method,
                                        certainty,
                                    )
                                )
                            queue.append(target)
                        elif sql_record is None:
                            unresolved = f"{target_owner}#{call.method}"
                            certainty = "possible" if candidates else "unknown"
                            attributes = {
                                "receiver": call.receiver,
                                "method": call.method,
                                "argument_count": call.argument_count,
                                "candidate_stable_keys": [
                                    candidate.key for candidate in candidates
                                ],
                            }
                            add_relation(
                                RelationDraft(
                                    relation_key("java_call", current.key, unresolved),
                                    "java_call",
                                    current.key,
                                    None,
                                    unresolved,
                                    certainty,
                                    attributes,
                                    current.evidence,
                                )
                            )
                            node_id = len(route.flow.nodes) + 1
                            route.flow.nodes.append(
                                FlowNodeDraft(
                                    node_id,
                                    "external_call",
                                    unresolved,
                                    (
                                        "Multiple matching declarations; call target remains "
                                        "possible."
                                        if candidates
                                        else "No declaration was available; call target remains "
                                        "unknown."
                                    ),
                                    node_id - 1,
                                    certainty,
                                    [current.evidence],
                                )
                            )
                            route.flow.links.append(
                                FlowLinkDraft(
                                    current_node_id, node_id, "next", call.method, certainty
                                )
                            )
                        if sql_record is None:
                            continue
                        attributes = {
                            "receiver": call.receiver,
                            "method": call.method,
                            "argument_count": call.argument_count,
                        }
                        add_relation(
                            RelationDraft(
                                relation_key("java_sql_call", current.key, sql_record.key),
                                "java_sql_call",
                                current.key,
                                sql_record.key,
                                None,
                                "certain",
                                attributes,
                                current.evidence,
                            )
                        )
                        if sql_record.key in linked_statements:
                            continue
                        linked_statements.add(sql_record.key)
                        add_relation(
                            RelationDraft(
                                relation_key("flow_sql", route.key, sql_record.key),
                                "flow_sql_statement",
                                route.key,
                                sql_record.key,
                                None,
                                "certain",
                                {
                                    "binding": "explicit_field_type",
                                    "receiver": call.receiver,
                                    "method": call.method,
                                },
                                current.evidence,
                            )
                        )
                        node_id = len(route.flow.nodes) + 1
                        route.flow.nodes.append(
                            FlowNodeDraft(
                                node_id,
                                "data_operation",
                                sql_record.qualified_name,
                                f"MyBatis {sql_record.access_kind} statement",
                                node_id - 1,
                                "certain",
                                [sql_record.evidence],
                                sql_statement_key=sql_record.key,
                            )
                        )
                        route.flow.links.append(
                            FlowLinkDraft(
                                current_node_id,
                                node_id,
                                "data_usage",
                                sql_record.access_kind,
                                "certain",
                            )
                        )

    @staticmethod
    def _target_owner(
        owner: str,
        receiver: str | None,
        field_types: dict[str, dict[str, str]],
    ) -> str | None:
        if receiver in {None, "this"}:
            return owner
        if receiver.isidentifier():
            return field_types.get(owner, {}).get(receiver)
        return None


JAVA_ADAPTER = JavaSpringMyBatisAdapter()

