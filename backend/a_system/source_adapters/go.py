from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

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
from .embedded_sql import add_embedded_sql

_DATABASE_SQL_METHODS = frozenset(
    {
        "Query",
        "QueryContext",
        "QueryRow",
        "QueryRowContext",
        "Exec",
        "ExecContext",
        "Prepare",
        "PrepareContext",
    }
)
_DATABASE_SQL_TYPES = frozenset({"DB", "Tx", "Conn"})
_DATABASE_SQL_FACTORIES = frozenset({"Open", "OpenDB"})
_DATABASE_SQL_DERIVATIONS = frozenset({"Begin", "BeginTx", "Conn"})
_GO_NESTED_SCOPES = frozenset(
    {
        "block",
        "if_statement",
        "for_statement",
        "expression_switch_statement",
        "type_switch_statement",
        "select_statement",
    }
)


@dataclass(frozen=True, slots=True)
class _Callable:
    key: str
    kind: str
    name: str
    package: str
    owner: str | None
    receiver_name: str | None
    path: str
    source: bytes
    node: Any
    imports: dict[str, str]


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


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] in {'"', "`"} and value[-1] == value[0]:
        return value[1:-1]
    return value


def _walk(node: Any):  # type: ignore[no-untyped-def]
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _field_nodes(node: Any, name: str) -> list[Any]:
    nodes = list(node.children_by_field_name(name))
    if nodes:
        return nodes
    value = node.child_by_field_name(name)
    return [value] if value is not None else []


def _string_literal(source: bytes, node: Any) -> str | None:
    value = _text(source, node)
    if node.type == "raw_string_literal":
        return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == "`" else None
    if node.type != "interpreted_string_literal":
        return None
    try:
        decoded = json.loads(value)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, str) else None


def _database_sql_receivers(
    source: bytes, root: Any, imports: dict[str, str]
) -> frozenset[str]:
    aliases = {alias for alias, import_path in imports.items() if import_path == "database/sql"}
    if not aliases:
        return frozenset()
    receivers: set[str] = set()
    for node in _walk(root):
        if node.type not in {"parameter_declaration", "var_spec"}:
            continue
        type_node = node.child_by_field_name("type")
        type_name = "".join(_text(source, type_node).split()).lstrip("*")
        if not any(
            type_name == f"{alias}.{sql_type}"
            for alias in aliases
            for sql_type in _DATABASE_SQL_TYPES
        ):
            continue
        names = _field_nodes(node, "name")
        if not names:
            names = [child for child in node.named_children if child.type == "identifier"]
        receivers.update(name for item in names if (name := _text(source, item)))
    return frozenset(receivers)


def _short_var_database_sql_receiver(
    source: bytes,
    node: Any,
    imports: dict[str, str],
    known_receivers: set[str],
) -> str | None:
    if node.type != "short_var_declaration":
        return None
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or right is None or not left.named_children or not right.named_children:
        return None
    name_node = left.named_children[0]
    call = right.named_children[0]
    if name_node.type != "identifier" or call.type != "call_expression":
        return None
    function = call.child_by_field_name("function")
    if function is None or function.type != "selector_expression":
        return None
    operand = _text(source, function.child_by_field_name("operand"))
    field = _text(source, function.child_by_field_name("field"))
    from_factory = (
        imports.get(operand) == "database/sql" and field in _DATABASE_SQL_FACTORIES
    )
    from_receiver = operand in known_receivers and field in _DATABASE_SQL_DERIVATIONS
    if not from_factory and not from_receiver:
        return None
    name = _text(source, name_node)
    return name if name and name != "_" else None


class GoAdapter:
    key = "go"
    suffixes = frozenset({".go"})
    suffix_languages = {".go": "go"}
    capabilities = (Capability("go_syntax", "Go syntax and conservative calls"),)
    tools = (
        Tool(
            "tree-sitter-go",
            "package:tree-sitter-go",
            "Tree-sitter Go",
            27,
            ("package:tree-sitter",),
        ),
    )

    def analyze(
        self,
        *,
        repository_name: str,
        files: tuple[tuple[str, bytes], ...],
    ) -> AdapterResult:
        result = AdapterResult()
        prefix = f"repo:{stable_component(repository_name)}"
        callables: list[_Callable] = []
        package_keys: dict[str, str] = {}
        parsed_files: list[tuple[str, bytes, Any, str, str, dict[str, str]]] = []
        sql_positions: dict[str, int] = {}

        for path, source in files:
            if PurePosixPath(path).suffix.lower() != ".go":
                continue
            root = self._parse(result, path, source)
            if root is None:
                continue
            package_clause = next(
                (child for child in root.named_children if child.type == "package_clause"),
                None,
            )
            package_node = (
                package_clause.child_by_field_name("name")
                if package_clause is not None
                else None
            )
            if package_node is None and package_clause is not None:
                package_node = next(
                    (
                        child
                        for child in package_clause.named_children
                        if child.type == "package_identifier"
                    ),
                    None,
                )
            package = _text(source, package_node)
            if not package or package_clause is None:
                result.limitations.append(
                    f"Go package declaration was not resolved in {path}; the file was skipped."
                )
                continue

            package_key = package_keys.get(package)
            if package_key is None:
                package_key = f"{prefix}:go:package:{stable_component(package)}"
                package_keys[package] = package_key
                result.facts.append(
                    FactDraft(
                        package_key,
                        "go_package",
                        package,
                        package,
                        {
                            "source_path": path,
                            "repository_name": repository_name,
                        },
                        EvidenceRef(path, f"package {package}", _span(package_clause)),
                    )
                )

            imports = self._add_imports(
                result,
                prefix,
                repository_name,
                package,
                package_key,
                path,
                source,
                root,
            )
            self._add_declarations(
                result,
                callables,
                prefix,
                repository_name,
                package,
                path,
                source,
                root,
                imports,
            )
            parsed_files.append((path, source, root, package, package_key, imports))
            if root.has_error:
                result.limitations.append(
                    f"Go parse contains syntax errors in {path}; only valid declarations and "
                    "relations were retained."
                )

        functions: dict[tuple[str, str], list[_Callable]] = {}
        methods: dict[tuple[str, str, str], list[_Callable]] = {}
        for declaration in callables:
            if declaration.kind == "function":
                functions.setdefault((declaration.package, declaration.name), []).append(
                    declaration
                )
            elif declaration.owner is not None:
                methods.setdefault(
                    (declaration.package, declaration.owner, declaration.name), []
                ).append(declaration)

        for declaration in callables:
            self._add_calls(
                result,
                repository_name,
                declaration,
                functions,
                methods,
                sql_positions,
            )
        for path, source, root, package, package_key, imports in parsed_files:
            self._add_package_calls(
                result,
                repository_name,
                package_key,
                package,
                path,
                source,
                root,
                imports,
                functions,
                sql_positions,
            )
        return result

    @staticmethod
    def _parse(result: AdapterResult, path: str, source: bytes):  # type: ignore[no-untyped-def]
        try:
            import tree_sitter_go
            from tree_sitter import Language, Parser

            parser = Parser(Language(tree_sitter_go.language()))
            return parser.parse(source).root_node
        except ImportError as exc:
            result.limitations.append(
                f"Tree-sitter Go is not installed; {path} was not analyzed "
                f"({exc.name or type(exc).__name__})."
            )
        except Exception as exc:
            result.limitations.append(
                f"Tree-sitter Go failed for {path}: {type(exc).__name__}."
            )
        return None

    @staticmethod
    def _add_imports(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        package: str,
        package_key: str,
        path: str,
        source: bytes,
        root: Any,
    ) -> dict[str, str]:
        aliases: dict[str, str] = {}
        position = 0
        for declaration in root.named_children:
            if declaration.type != "import_declaration":
                continue
            specs = [node for node in _walk(declaration) if node.type == "import_spec"]
            for spec in specs:
                path_node = spec.child_by_field_name("path")
                if path_node is None:
                    path_node = next(
                        (
                            child
                            for child in spec.named_children
                            if child.type in {"interpreted_string_literal", "raw_string_literal"}
                        ),
                        None,
                    )
                import_path = _unquote(_text(source, path_node))
                if not import_path:
                    continue
                position += 1
                alias_node = spec.child_by_field_name("name")
                alias = _text(source, alias_node)
                if not alias:
                    alias = import_path.rstrip("/").rsplit("/", 1)[-1]
                if alias not in {"_", "."}:
                    aliases[alias] = import_path
                key = (
                    f"{prefix}:go:import:{stable_component(package)}:"
                    f"{stable_component(path)}:{position}"
                )
                evidence = EvidenceRef(path, f"import {import_path}", _span(spec))
                result.facts.append(
                    FactDraft(
                        key,
                        "go_import",
                        alias,
                        import_path,
                        {
                            "source_path": path,
                            "repository_name": repository_name,
                            "package": package,
                            "alias": alias,
                            "import_path": import_path,
                        },
                        evidence,
                    )
                )
                result.relations.append(
                    RelationDraft(
                        relation_key("go_import", package_key, key, import_path),
                        "go_import",
                        package_key,
                        key,
                        import_path,
                        "declared",
                        {"alias": alias, "import_path": import_path},
                        evidence,
                    )
                )
        return aliases

    def _add_declarations(
        self,
        result: AdapterResult,
        callables: list[_Callable],
        prefix: str,
        repository_name: str,
        package: str,
        path: str,
        source: bytes,
        root: Any,
        imports: dict[str, str],
    ) -> None:
        for declaration in root.named_children:
            if declaration.type == "function_declaration":
                self._add_callable(
                    result,
                    callables,
                    prefix,
                    repository_name,
                    package,
                    path,
                    source,
                    declaration,
                    imports,
                    "function",
                )
            elif declaration.type == "method_declaration":
                self._add_callable(
                    result,
                    callables,
                    prefix,
                    repository_name,
                    package,
                    path,
                    source,
                    declaration,
                    imports,
                    "method",
                )
            elif declaration.type == "type_declaration":
                self._add_types(
                    result,
                    prefix,
                    repository_name,
                    package,
                    path,
                    source,
                    declaration,
                )
            elif declaration.type in {"const_declaration", "var_declaration"}:
                self._add_values(
                    result,
                    prefix,
                    repository_name,
                    package,
                    path,
                    source,
                    declaration,
                    "const" if declaration.type == "const_declaration" else "var",
                )

    @staticmethod
    def _add_callable(
        result: AdapterResult,
        callables: list[_Callable],
        prefix: str,
        repository_name: str,
        package: str,
        path: str,
        source: bytes,
        node: Any,
        imports: dict[str, str],
        kind: str,
    ) -> None:
        name = _text(source, node.child_by_field_name("name"))
        if not name:
            return
        owner = None
        receiver_name = None
        if kind == "method":
            receiver = node.child_by_field_name("receiver")
            owner, receiver_name = GoAdapter._receiver(source, receiver)
            if owner is None:
                return
        qualified = (
            f"{package}.{owner}.{name}" if owner is not None else f"{package}.{name}"
        )
        key = f"{prefix}:go:{kind}:{stable_component(qualified)}"
        parameters = node.child_by_field_name("parameters")
        result_node = node.child_by_field_name("result")
        evidence = EvidenceRef(path, qualified, _span(node))
        result.facts.append(
            FactDraft(
                key,
                f"go_{kind}",
                name,
                qualified,
                {
                    "source_path": path,
                    "repository_name": repository_name,
                    "package": package,
                    "owner": owner,
                    "receiver_name": receiver_name,
                    "parameters": _text(source, parameters),
                    "result": _text(source, result_node) or None,
                },
                evidence,
            )
        )
        callables.append(
            _Callable(
                key,
                kind,
                name,
                package,
                owner,
                receiver_name,
                path,
                source,
                node,
                imports,
            )
        )

    @staticmethod
    def _receiver(source: bytes, receiver: Any | None) -> tuple[str | None, str | None]:
        if receiver is None:
            return None, None
        parameter = next(
            (node for node in _walk(receiver) if node.type == "parameter_declaration"),
            None,
        )
        if parameter is None:
            return None, None
        names = _field_nodes(parameter, "name")
        receiver_name = _text(source, names[0]) if names else None
        type_node = parameter.child_by_field_name("type")
        if type_node is None:
            return None, receiver_name
        owner_node = next(
            (
                node
                for node in _walk(type_node)
                if node.type in {"type_identifier", "identifier"}
            ),
            None,
        )
        owner = _text(source, owner_node)
        return (owner or None), receiver_name

    @staticmethod
    def _add_types(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        package: str,
        path: str,
        source: bytes,
        declaration: Any,
    ) -> None:
        specs = [
            node
            for node in _walk(declaration)
            if node.type in {"type_spec", "type_alias"}
        ]
        for spec in specs:
            name = _text(source, spec.child_by_field_name("name"))
            type_node = spec.child_by_field_name("type")
            if not name:
                continue
            kind = {
                "struct_type": "struct",
                "interface_type": "interface",
            }.get(type_node.type if type_node is not None else "", "type")
            qualified = f"{package}.{name}"
            evidence = EvidenceRef(path, qualified, _span(spec))
            result.facts.append(
                FactDraft(
                    f"{prefix}:go:{kind}:{stable_component(qualified)}",
                    f"go_{kind}",
                    name,
                    qualified,
                    {
                        "source_path": path,
                        "repository_name": repository_name,
                        "package": package,
                        "definition": _text(source, spec)[:4_000],
                    },
                    evidence,
                )
            )

    @staticmethod
    def _add_values(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        package: str,
        path: str,
        source: bytes,
        declaration: Any,
        kind: str,
    ) -> None:
        spec_type = "const_spec" if kind == "const" else "var_spec"
        specs = [node for node in _walk(declaration) if node.type == spec_type]
        for spec in specs:
            names = _field_nodes(spec, "name")
            if not names:
                names = [
                    child for child in spec.named_children if child.type == "identifier"
                ]
            for name_node in names:
                name = _text(source, name_node)
                if not name:
                    continue
                qualified = f"{package}.{name}"
                result.facts.append(
                    FactDraft(
                        f"{prefix}:go:{kind}:{stable_component(qualified)}",
                        f"go_{kind}",
                        name,
                        qualified,
                        {
                            "source_path": path,
                            "repository_name": repository_name,
                            "package": package,
                            "declaration": _text(source, spec)[:2_000],
                        },
                        EvidenceRef(path, qualified, _span(spec)),
                    )
                )

    def _add_calls(
        self,
        result: AdapterResult,
        repository_name: str,
        declaration: _Callable,
        functions: dict[tuple[str, str], list[_Callable]],
        methods: dict[tuple[str, str, str], list[_Callable]],
        sql_positions: dict[str, int],
    ) -> None:
        body = declaration.node.child_by_field_name("body")
        if body is None:
            return
        self._walk_calls(
            result,
            repository_name,
            declaration.key,
            declaration.package,
            declaration.owner,
            declaration.receiver_name,
            declaration.path,
            declaration.source,
            body,
            declaration.imports,
            functions,
            methods,
            _database_sql_receivers(
                declaration.source, declaration.node, declaration.imports
            ),
            sql_positions,
        )

    def _add_package_calls(
        self,
        result: AdapterResult,
        repository_name: str,
        package_key: str,
        package: str,
        path: str,
        source: bytes,
        root: Any,
        imports: dict[str, str],
        functions: dict[tuple[str, str], list[_Callable]],
        sql_positions: dict[str, int],
    ) -> None:
        database_sql_receivers = _database_sql_receivers(source, root, imports)
        for child in root.named_children:
            if child.type not in {"const_declaration", "var_declaration"}:
                continue
            self._walk_calls(
                result,
                repository_name,
                package_key,
                package,
                None,
                None,
                path,
                source,
                child,
                imports,
                functions,
                {},
                database_sql_receivers,
                sql_positions,
            )

    @staticmethod
    def _walk_calls(
        result: AdapterResult,
        repository_name: str,
        source_key: str,
        package: str,
        owner: str | None,
        receiver_name: str | None,
        path: str,
        source: bytes,
        root: Any,
        imports: dict[str, str],
        functions: dict[tuple[str, str], list[_Callable]],
        methods: dict[tuple[str, str, str], list[_Callable]],
        database_sql_receivers: frozenset[str],
        sql_positions: dict[str, int],
    ) -> None:
        def visit(
            node: Any,
            receivers: set[str],
            *,
            is_root: bool = False,
        ) -> None:
            if not is_root and node.type == "func_literal":
                return
            inferred_receiver = _short_var_database_sql_receiver(
                source, node, imports, receivers
            )
            if inferred_receiver is not None:
                receivers.add(inferred_receiver)
            if node.type == "call_expression":
                function = node.child_by_field_name("function")
                callee = _text(source, function)
                target: _Callable | None = None
                imported_from: str | None = None
                if function is not None and function.type == "identifier":
                    candidates = functions.get((package, callee), [])
                    if len(candidates) == 1:
                        target = candidates[0]
                elif function is not None and function.type == "selector_expression":
                    operand = _text(source, function.child_by_field_name("operand"))
                    field = _text(source, function.child_by_field_name("field"))
                    imported_from = imports.get(operand)
                    if imported_from is None and owner and operand == receiver_name:
                        candidates = methods.get((package, owner, field), [])
                        if len(candidates) == 1:
                            target = candidates[0]
                arguments = node.child_by_field_name("arguments")
                evidence = EvidenceRef(path, callee or "call", _span(node))
                if (
                    function is not None
                    and function.type == "selector_expression"
                    and field in _DATABASE_SQL_METHODS
                    and operand in receivers
                    and arguments is not None
                ):
                    argument_nodes = list(arguments.named_children)
                    sql_argument_index = 1 if field.endswith("Context") else 0
                    if len(argument_nodes) > sql_argument_index:
                        sql_argument = argument_nodes[sql_argument_index]
                        position = sql_positions.get(source_key, 0)
                        add_embedded_sql(
                            result,
                            repository_name=repository_name,
                            source_key=source_key,
                            source_path=path,
                            evidence=EvidenceRef(
                                path,
                                f"{field} SQL argument",
                                _span(sql_argument),
                            ),
                            statement_kind="go_database_sql",
                            position=position,
                            raw_text=_string_literal(source, sql_argument),
                        )
                        sql_positions[source_key] = position + 1
                result.relations.append(
                    RelationDraft(
                        relation_key("go_call", source_key, path, str(node.start_byte), callee),
                        "go_call",
                        source_key,
                        target.key if target is not None else None,
                        None if target is not None else callee or "dynamic call",
                        "possible" if target is not None else "unknown",
                        {
                            "callee": callee,
                            "argument_count": (
                                len(arguments.named_children) if arguments is not None else 0
                            ),
                            "import_path": imported_from,
                        },
                        evidence,
                    )
                )
            for child in node.named_children:
                child_receivers = (
                    set(receivers) if child.type in _GO_NESTED_SCOPES else receivers
                )
                visit(child, child_receivers)

        visit(root, set(database_sql_receivers), is_root=True)


GO_ADAPTER = GoAdapter()
