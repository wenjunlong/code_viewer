from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class SourceSpan:
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    start_byte: int
    end_byte: int


@dataclass(slots=True)
class JavaDeclaration:
    kind: str
    name: str
    qualified_name: str
    signature: str | None
    span: SourceSpan
    annotations: list[str] = field(default_factory=list)
    route: dict[str, Any] | None = None
    calls: list[JavaCall] = field(default_factory=list)
    controls: list[JavaControl] = field(default_factory=list)
    parameter_count: int | None = None


@dataclass(frozen=True, slots=True)
class JavaCall:
    receiver: str | None
    method: str
    argument_count: int
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class JavaControl:
    kind: str
    expression: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class JavaAnalysis:
    status: str
    declarations: list[JavaDeclaration]
    field_types: dict[str, dict[str, str]] = field(default_factory=dict)
    limitation: str | None = None
    imports: set[str] = field(default_factory=set)


def _span(node: Any) -> SourceSpan:
    return SourceSpan(
        start_line=node.start_point.row + 1,
        start_col=node.start_point.column + 1,
        end_line=node.end_point.row + 1,
        end_col=node.end_point.column + 1,
        start_byte=node.start_byte,
        end_byte=node.end_byte,
    )


def _text(source: bytes, node: Any | None) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Any):  # type: ignore[no-untyped-def]
    yield node
    for child in node.children:
        yield from _walk(child)


def _annotations(source: bytes, node: Any) -> list[str]:
    modifiers = next((child for child in node.children if child.type == "modifiers"), None)
    if modifiers is None:
        return []
    return [
        _text(source, child)
        for child in modifiers.children
        if child.type in {"annotation", "marker_annotation"}
    ]


def _mapping(annotations: list[str]) -> dict[str, Any] | None:
    methods = {
        "GetMapping": "GET",
        "PostMapping": "POST",
        "PutMapping": "PUT",
        "DeleteMapping": "DELETE",
        "PatchMapping": "PATCH",
    }
    for annotation in annotations:
        match = re.match(r"@(?:[\w.]+\.)?(\w+)", annotation)
        if not match:
            continue
        name = match.group(1)
        method = methods.get(name)
        if method is None and name != "RequestMapping":
            continue
        paths = re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"', annotation)
        if name == "RequestMapping":
            method_match = re.search(r"RequestMethod\.(GET|POST|PUT|DELETE|PATCH)", annotation)
            method = method_match.group(1) if method_match else None
        return {"method": method, "paths": paths, "declaration": annotation}
    return None


def _signature(source: bytes, node: Any, name: str) -> str:
    parameters = node.child_by_field_name("parameters")
    if parameters is None:
        return f"{name}()"
    types: list[str] = []
    for parameter in parameters.named_children:
        type_node = parameter.child_by_field_name("type")
        if type_node is None:
            continue
        type_name = re.sub(r"\s+", "", _text(source, type_node))
        if parameter.type == "spread_parameter":
            type_name += "..."
        types.append(type_name)
    return f"{name}({','.join(types)})"


def _parameter_count(node: Any) -> int:
    parameters = node.child_by_field_name("parameters")
    return len(parameters.named_children) if parameters is not None else 0


def analyze_java(source: bytes) -> JavaAnalysis:
    try:
        import tree_sitter_java
        from tree_sitter import Language, Parser
    except ImportError:
        return JavaAnalysis(
            "not_available",
            [],
            {},
            "Tree-sitter Java is not installed; Java declarations and routes were not generated.",
        )
    try:
        language = Language(tree_sitter_java.language())
        parser = Parser(language)
        tree = parser.parse(source)
    except Exception as exc:
        return JavaAnalysis("failed", [], {}, f"Tree-sitter Java failed: {type(exc).__name__}")

    package = ""
    declarations: list[JavaDeclaration] = []
    field_types: dict[str, dict[str, str]] = {}
    imports: set[str] = set()
    type_stack: list[str] = []

    def visit(node: Any) -> None:
        nonlocal package
        if node.type == "import_declaration":
            if not _text(source, node).lstrip().startswith("import static "):
                name = next(
                    (child for child in node.named_children if child.type != "asterisk"),
                    None,
                )
                imported = _text(source, name)
                if any(child.type == "asterisk" for child in node.named_children):
                    imported += ".*"
                if imported:
                    imports.add(imported)
            return
        if node.type == "package_declaration":
            name = node.child_by_field_name("name")
            if name is None and node.named_children:
                name = node.named_children[0]
            package = _text(source, name)
        type_kinds = {
            "class_declaration": "class",
            "interface_declaration": "interface",
            "record_declaration": "record",
            "enum_declaration": "enum",
        }
        if node.type in type_kinds:
            name = _text(source, node.child_by_field_name("name"))
            qualified = ".".join(part for part in [package, *type_stack, name] if part)
            annotations = _annotations(source, node)
            declarations.append(
                JavaDeclaration(
                    type_kinds[node.type],
                    name,
                    qualified,
                    None,
                    _span(node),
                    annotations,
                    _mapping(annotations),
                )
            )
            type_stack.append(name)
            for child in node.children:
                visit(child)
            type_stack.pop()
            return
        if node.type == "field_declaration" and type_stack:
            owner = ".".join(part for part in [package, *type_stack] if part)
            type_name = _text(source, node.child_by_field_name("type"))
            resolved_type = type_name if "." in type_name else ".".join([package, type_name])
            fields = field_types.setdefault(owner, {})
            for child in node.children:
                if child.type == "variable_declarator":
                    field_name = _text(source, child.child_by_field_name("name"))
                    if field_name:
                        fields[field_name] = resolved_type
        if node.type in {"method_declaration", "constructor_declaration"}:
            name = _text(source, node.child_by_field_name("name"))
            qualified_owner = ".".join(part for part in [package, *type_stack] if part)
            signature = _signature(source, node, name)
            annotations = _annotations(source, node)
            calls: list[JavaCall] = []
            controls: list[JavaControl] = []
            body = node.child_by_field_name("body")
            if body is not None:
                for descendant in _walk(body):
                    if descendant.type != "method_invocation":
                        continue
                    receiver = _text(source, descendant.child_by_field_name("object")) or None
                    method = _text(source, descendant.child_by_field_name("name"))
                    if method:
                        arguments = descendant.child_by_field_name("arguments")
                        argument_count = (
                            len(arguments.named_children) if arguments is not None else 0
                        )
                        calls.append(JavaCall(receiver, method, argument_count, _span(descendant)))
                    continue
                for descendant in _walk(body):
                    control_fields = {
                        "if_statement": ("condition", "condition"),
                        "while_statement": ("loop", "condition"),
                        "for_statement": ("loop", "condition"),
                        "enhanced_for_statement": ("loop", "value"),
                        "catch_clause": ("exception", "parameter"),
                    }
                    control = control_fields.get(descendant.type)
                    if control is None:
                        continue
                    kind, field_name = control
                    expression = _text(source, descendant.child_by_field_name(field_name))
                    controls.append(JavaControl(kind, expression, _span(descendant)))
            declarations.append(
                JavaDeclaration(
                    "constructor" if node.type == "constructor_declaration" else "method",
                    name,
                    f"{qualified_owner}#{signature}",
                    signature,
                    _span(node),
                    annotations,
                    _mapping(annotations),
                    calls,
                    controls,
                    _parameter_count(node),
                )
            )
        for child in node.children:
            visit(child)

    visit(tree.root_node)
    status = "partial" if tree.root_node.has_error else "complete"
    limitation = (
        "Java parse contains syntax errors; only valid declarations were retained."
        if tree.root_node.has_error
        else None
    )
    return JavaAnalysis(status, declarations, field_types, limitation, imports)
