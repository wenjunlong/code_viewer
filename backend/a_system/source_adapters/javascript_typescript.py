from __future__ import annotations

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

_JAVASCRIPT_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".jsx"})
_TYPESCRIPT_SUFFIXES = frozenset({".ts", ".mts", ".cts", ".tsx"})
_CALLABLE_NODES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "generator_function",
        "arrow_function",
        "method_definition",
    }
)
_SQL_CALL_NAMES = frozenset(
    {
        "query",
        "execute",
        "raw",
        "queryRaw",
        "executeRaw",
        "$queryRaw",
        "$executeRaw",
        "queryRawUnsafe",
        "executeRawUnsafe",
    }
)


@dataclass(frozen=True, slots=True)
class _Declaration:
    key: str
    kind: str
    name: str
    owner: str | None
    node: Any


@dataclass(frozen=True, slots=True)
class _SqlBindings:
    receivers: frozenset[str]
    tags: frozenset[str]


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
    if len(value) >= 2 and value[0] in {"'", '"', "`"} and value[-1] == value[0]:
        return value[1:-1]
    return value


def _module_name(path: str) -> str:
    suffix = PurePosixPath(path).suffix
    return path[: -len(suffix)] if suffix else path


def _named_descendants(node: Any):  # type: ignore[no-untyped-def]
    yield node
    for child in node.named_children:
        yield from _named_descendants(child)


def _language_for_suffix(suffix: str):  # type: ignore[no-untyped-def]
    from tree_sitter import Language

    if suffix in _JAVASCRIPT_SUFFIXES:
        import tree_sitter_javascript

        return Language(tree_sitter_javascript.language())

    import tree_sitter_typescript

    language = (
        tree_sitter_typescript.language_tsx()
        if suffix == ".tsx"
        else tree_sitter_typescript.language_typescript()
    )
    return Language(language)


class JavaScriptTypeScriptAdapter:
    key = "javascript-typescript"
    suffixes = _JAVASCRIPT_SUFFIXES | _TYPESCRIPT_SUFFIXES
    suffix_languages = {
        **dict.fromkeys(_JAVASCRIPT_SUFFIXES, "javascript"),
        **dict.fromkeys(_TYPESCRIPT_SUFFIXES, "typescript"),
    }
    capabilities = (
        Capability("javascript_typescript_syntax", "JavaScript and TypeScript syntax"),
        Capability("ecmascript_modules", "ECMAScript imports and exports"),
    )
    tools = (
        Tool(
            "tree-sitter-javascript",
            "package:tree-sitter-javascript",
            "Tree-sitter JavaScript",
            25,
            ("package:tree-sitter",),
        ),
        Tool(
            "tree-sitter-typescript",
            "package:tree-sitter-typescript",
            "Tree-sitter TypeScript",
            26,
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
        for path, source in files:
            suffix = PurePosixPath(path).suffix.lower()
            if suffix not in self.suffixes:
                continue
            self._analyze_file(result, prefix, repository_name, path, source, suffix)
        return result

    def _analyze_file(
        self,
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        path: str,
        source: bytes,
        suffix: str,
    ) -> None:
        language_name = "TypeScript" if suffix in _TYPESCRIPT_SUFFIXES else "JavaScript"
        try:
            from tree_sitter import Parser

            parser = Parser(_language_for_suffix(suffix))
            tree = parser.parse(source)
        except ImportError as exc:
            limitation = (
                f"Tree-sitter {language_name} is not installed; {path} was not analyzed "
                f"({exc.name or type(exc).__name__})."
            )
            if limitation not in result.limitations:
                result.limitations.append(limitation)
            return
        except Exception as exc:
            result.limitations.append(
                f"Tree-sitter {language_name} failed for {path}: {type(exc).__name__}."
            )
            return

        module_name = _module_name(path)
        dialect = "typescript" if suffix in _TYPESCRIPT_SUFFIXES else "javascript"
        module_key = f"{prefix}:{dialect}:module:{stable_component(module_name)}"
        module_evidence = EvidenceRef(path, module_name, _span(tree.root_node))
        result.facts.append(
            FactDraft(
                module_key,
                f"{dialect}_module",
                PurePosixPath(module_name).name,
                module_name,
                {
                    "source_path": path,
                    "repository_name": repository_name,
                    "dialect": dialect,
                    "module_kind": self._module_kind(suffix, tree.root_node),
                },
                module_evidence,
            )
        )

        declarations: list[_Declaration] = []
        self._collect_declarations(
            result,
            declarations,
            prefix,
            repository_name,
            module_name,
            path,
            source,
            tree.root_node,
            dialect,
            (),
            None,
        )
        by_name: dict[str, list[_Declaration]] = {}
        for declaration in declarations:
            by_name.setdefault(declaration.name, []).append(declaration)
        sql_bindings = self._sql_bindings(source, tree.root_node)

        self._collect_modules(
            result,
            prefix,
            repository_name,
            module_name,
            module_key,
            path,
            source,
            tree.root_node,
            dialect,
            declarations,
            by_name,
        )
        for declaration in declarations:
            if declaration.kind not in {"function", "method"}:
                continue
            self._collect_calls(
                result,
                repository_name,
                declaration.key,
                declaration.owner,
                declaration.node,
                path,
                source,
                by_name,
                sql_bindings,
            )
        self._collect_calls(
            result,
            repository_name,
            module_key,
            None,
            tree.root_node,
            path,
            source,
            by_name,
            sql_bindings,
            skip_nested_callables=True,
        )

        if tree.root_node.has_error:
            result.limitations.append(
                f"{language_name} parse contains syntax errors in {path}; only valid "
                "declarations and relations were retained."
            )

    @staticmethod
    def _module_kind(suffix: str, root: Any) -> str:
        if suffix in {".mjs", ".mts"}:
            return "esm"
        if suffix in {".cjs", ".cts"}:
            return "commonjs"
        if any(
            child.type in {"import_statement", "export_statement"}
            for child in root.named_children
        ):
            return "esm"
        return "unspecified"

    def _collect_declarations(
        self,
        result: AdapterResult,
        declarations: list[_Declaration],
        prefix: str,
        repository_name: str,
        module_name: str,
        path: str,
        source: bytes,
        node: Any,
        dialect: str,
        scope: tuple[str, ...],
        owner: str | None,
    ) -> None:
        declaration_types = {
            "class_declaration": "class",
            "function_declaration": "function",
            "generator_function_declaration": "function",
        }
        if dialect == "typescript":
            declaration_types.update(
                {
                    "interface_declaration": "interface",
                    "type_alias_declaration": "type",
                    "enum_declaration": "enum",
                }
            )

        kind = declaration_types.get(node.type)
        name_node = node.child_by_field_name("name")
        name = _text(source, name_node)
        if kind is not None and name:
            qualified = "#".join((module_name, ".".join((*scope, name))))
            declaration = self._add_declaration(
                result,
                prefix,
                repository_name,
                path,
                source,
                node,
                dialect,
                kind,
                name,
                qualified,
                owner,
            )
            declarations.append(declaration)
            next_owner = qualified if kind == "class" else owner
            next_scope = (*scope, name)
            for child in node.named_children:
                self._collect_declarations(
                    result,
                    declarations,
                    prefix,
                    repository_name,
                    module_name,
                    path,
                    source,
                    child,
                    dialect,
                    next_scope,
                    next_owner,
                )
            return

        if node.type == "method_definition":
            method_name = _text(source, node.child_by_field_name("name"))
            if method_name:
                qualified = "#".join((module_name, ".".join((*scope, method_name))))
                declarations.append(
                    self._add_declaration(
                        result,
                        prefix,
                        repository_name,
                        path,
                        source,
                        node,
                        dialect,
                        "method",
                        method_name,
                        qualified,
                        owner,
                    )
                )
                scope = (*scope, method_name)

        if node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            variable_name = _text(source, node.child_by_field_name("name"))
            if value is not None and value.type in _CALLABLE_NODES and variable_name.isidentifier():
                qualified = "#".join((module_name, ".".join((*scope, variable_name))))
                declarations.append(
                    self._add_declaration(
                        result,
                        prefix,
                        repository_name,
                        path,
                        source,
                        node,
                        dialect,
                        "function",
                        variable_name,
                        qualified,
                        owner,
                        callable_node=value,
                    )
                )

        for child in node.named_children:
            self._collect_declarations(
                result,
                declarations,
                prefix,
                repository_name,
                module_name,
                path,
                source,
                child,
                dialect,
                scope,
                owner,
            )

    @staticmethod
    def _add_declaration(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        path: str,
        source: bytes,
        node: Any,
        dialect: str,
        kind: str,
        name: str,
        qualified: str,
        owner: str | None,
        *,
        callable_node: Any | None = None,
    ) -> _Declaration:
        evidence = EvidenceRef(path, qualified, _span(node))
        key = f"{prefix}:{dialect}:{kind}:{stable_component(qualified)}"
        parameters = (callable_node or node).child_by_field_name("parameters")
        result.facts.append(
            FactDraft(
                key,
                f"{dialect}_{kind}",
                name,
                qualified,
                {
                    "source_path": path,
                    "repository_name": repository_name,
                    "dialect": dialect,
                    "owner": owner,
                    "parameter_count": (
                        len(parameters.named_children) if parameters is not None else None
                    ),
                    "declaration": _text(source, node)[:2_000],
                },
                evidence,
            )
        )
        return _Declaration(
            key,
            kind,
            name,
            owner,
            callable_node or node,
        )

    def _collect_modules(
        self,
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        module_name: str,
        module_key: str,
        path: str,
        source: bytes,
        root: Any,
        dialect: str,
        declarations: list[_Declaration],
        by_name: dict[str, list[_Declaration]],
    ) -> None:
        declaration_by_start = {item.node.start_byte: item for item in declarations}
        position = 0
        for node in root.named_children:
            if node.type not in {"import_statement", "export_statement"}:
                continue
            position += 1
            kind = "import" if node.type == "import_statement" else "export"
            evidence = EvidenceRef(path, f"{kind} declaration", _span(node))
            source_node = node.child_by_field_name("source")
            dependency = _unquote(_text(source, source_node)) or None
            key = f"{prefix}:{dialect}:{kind}:{stable_component(module_name)}:{position}"
            result.facts.append(
                FactDraft(
                    key,
                    f"{dialect}_{kind}",
                    f"{kind} {position}",
                    f"{module_name}:{kind}:{position}",
                    {
                        "source_path": path,
                        "repository_name": repository_name,
                        "dialect": dialect,
                        "module_specifier": dependency,
                        "declaration": _text(source, node)[:2_000],
                    },
                    evidence,
                )
            )
            if kind == "import":
                result.relations.append(
                    RelationDraft(
                        relation_key(
                            "ecmascript_import", module_key, str(position), dependency or ""
                        ),
                        "ecmascript_import",
                        module_key,
                        key,
                        dependency,
                        "declared",
                        {"module_specifier": dependency},
                        evidence,
                    )
                )
                continue

            targets = [
                item
                for start, item in declaration_by_start.items()
                if node.start_byte <= start < node.end_byte
            ]
            if not targets:
                exported_names = {
                    _text(source, item)
                    for item in _named_descendants(node)
                    if item.type in {"identifier", "type_identifier"}
                }
                targets = [
                    candidates[0]
                    for name in exported_names
                    if len(candidates := by_name.get(name, [])) == 1
                ]
            if targets:
                unique_targets = {target.key: target for target in targets}
                for target in unique_targets.values():
                    result.relations.append(
                        RelationDraft(
                            relation_key("ecmascript_export", key, target.key),
                            "ecmascript_export",
                            key,
                            target.key,
                            None,
                            "declared",
                            {"module_specifier": dependency},
                            evidence,
                        )
                    )
            else:
                result.relations.append(
                    RelationDraft(
                        relation_key("ecmascript_export", key, dependency or str(position)),
                        "ecmascript_export",
                        key,
                        None,
                        dependency or _text(source, node)[:500],
                        "declared",
                        {"module_specifier": dependency},
                        evidence,
                    )
                )

    def _collect_calls(
        self,
        result: AdapterResult,
        repository_name: str,
        source_key: str,
        owner: str | None,
        root: Any,
        path: str,
        source: bytes,
        by_name: dict[str, list[_Declaration]],
        sql_bindings: _SqlBindings,
        *,
        skip_nested_callables: bool = False,
    ) -> None:
        sql_position = 0
        shadowed = (
            frozenset()
            if skip_nested_callables
            else self._shadowed_names(source, root)
        )
        allowed_receivers = sql_bindings.receivers - shadowed
        allowed_tags = sql_bindings.tags - shadowed

        def visit(node: Any, *, is_root: bool = False) -> None:
            nonlocal sql_position
            if not is_root and node.type in _CALLABLE_NODES:
                return
            if node.type == "call_expression":
                function = node.child_by_field_name("function")
                callee = _text(source, function)
                embedded = self._embedded_sql(
                    source,
                    function,
                    node,
                    allowed_receivers,
                    allowed_tags,
                )
                if embedded is not None:
                    raw_text, statement_kind, template = embedded
                    add_embedded_sql(
                        result,
                        repository_name=repository_name,
                        source_key=source_key,
                        source_path=path,
                        evidence=EvidenceRef(path, callee or "sql", _span(template)),
                        statement_kind=statement_kind,
                        position=sql_position,
                        raw_text=raw_text,
                    )
                    sql_position += 1
                name, this_call = self._call_name(source, function)
                candidates = by_name.get(name, []) if name else []
                if this_call:
                    candidates = [item for item in candidates if item.owner == owner]
                elif function is not None and function.type == "identifier":
                    candidates = [item for item in candidates if item.kind == "function"]
                else:
                    candidates = []
                target = candidates[0] if len(candidates) == 1 else None
                arguments = node.child_by_field_name("arguments")
                evidence = EvidenceRef(path, callee or "call", _span(node))
                result.relations.append(
                    RelationDraft(
                        relation_key("ecmascript_call", source_key, str(node.start_byte), callee),
                        "ecmascript_call",
                        source_key,
                        target.key if target is not None else None,
                        None if target is not None else callee or "dynamic call",
                        "possible" if target is not None else "unknown",
                        {
                            "callee": callee,
                            "argument_count": (
                                len(arguments.named_children) if arguments is not None else 0
                            ),
                        },
                        evidence,
                    )
                )
            for child in node.named_children:
                visit(child)

        if skip_nested_callables:
            for child in root.named_children:
                if child.type not in _CALLABLE_NODES and child.type not in {
                    "class_declaration",
                    "class",
                }:
                    visit(child)
        else:
            body = root.child_by_field_name("body") or root
            visit(body, is_root=True)

    @staticmethod
    def _embedded_sql(
        source: bytes,
        function: Any | None,
        call: Any,
        allowed_receivers: frozenset[str],
        allowed_tags: frozenset[str],
    ) -> tuple[str | None, str, Any] | None:
        if function is None:
            return None
        arguments = call.child_by_field_name("arguments")
        callee_name, _this_call = JavaScriptTypeScriptAdapter._call_name(source, function)
        if function.type == "identifier" and callee_name in allowed_tags:
            if arguments is None or arguments.type != "template_string":
                return None
            return (
                JavaScriptTypeScriptAdapter._static_literal(source, arguments),
                "ecmascript_sql_tag",
                arguments,
            )
        if function.type != "member_expression":
            return None
        receiver = _text(source, function.child_by_field_name("object"))
        if (
            receiver not in allowed_receivers
            or callee_name not in _SQL_CALL_NAMES
            or arguments is None
        ):
            return None
        literal = (
            arguments
            if arguments.type == "template_string"
            else next(iter(arguments.named_children), None)
        )
        if literal is None:
            return None
        if literal.type not in {"string", "template_string"}:
            return None, "ecmascript_database_api", call
        return (
            JavaScriptTypeScriptAdapter._static_literal(source, literal),
            "ecmascript_database_api",
            call,
        )

    @staticmethod
    def _static_literal(source: bytes, node: Any) -> str | None:
        if node.type == "template_string" and any(
            child.type == "template_substitution" for child in node.named_children
        ):
            return None
        return _unquote(_text(source, node))

    @staticmethod
    def _sql_bindings(source: bytes, root: Any) -> _SqlBindings:
        constructors: set[str] = set()
        tags: set[str] = set()
        constructor_packages = {
            "pg": {"Pool", "Client"},
            "@prisma/client": {"PrismaClient"},
        }
        tag_packages = {"drizzle-orm", "postgres"}

        for node in root.named_children:
            if node.type != "import_statement":
                continue
            package = _unquote(_text(source, node.child_by_field_name("source")))
            clause = next(
                (child for child in node.named_children if child.type == "import_clause"),
                None,
            )
            if clause is None:
                continue
            for specifier in (
                item for item in _named_descendants(clause) if item.type == "import_specifier"
            ):
                imported = _text(source, specifier.child_by_field_name("name"))
                local = _text(source, specifier.child_by_field_name("alias")) or imported
                if imported in constructor_packages.get(package, set()):
                    constructors.add(local)
                if package in tag_packages and imported == "sql":
                    tags.add(local)
            direct_names = [
                child for child in clause.named_children if child.type == "identifier"
            ]
            if package == "postgres" and direct_names:
                local = _text(source, direct_names[0])
                if local == "sql":
                    tags.add(local)

        receivers: set[str] = set()
        for declaration in root.named_children:
            if (
                declaration.type != "lexical_declaration"
                or not _text(source, declaration).lstrip().startswith("const ")
            ):
                continue
            for declarator in (
                item
                for item in _named_descendants(declaration)
                if item.type == "variable_declarator"
            ):
                value = declarator.child_by_field_name("value")
                if value is None or value.type != "new_expression":
                    continue
                constructor = _text(source, value.child_by_field_name("constructor"))
                name = _text(source, declarator.child_by_field_name("name"))
                if constructor in constructors and name.isidentifier():
                    receivers.add(name)
        return _SqlBindings(frozenset(receivers), frozenset(tags))

    @staticmethod
    def _shadowed_names(source: bytes, root: Any) -> frozenset[str]:
        names: set[str] = set()
        parameters = root.child_by_field_name("parameters")
        if parameters is not None:
            names.update(
                _text(source, item)
                for item in _named_descendants(parameters)
                if item.type == "identifier"
            )
        body = root.child_by_field_name("body")
        if body is not None:
            for item in _named_descendants(body):
                if item.type == "variable_declarator":
                    name_node = item.child_by_field_name("name")
                    if name_node is not None:
                        names.update(
                            _text(source, descendant)
                            for descendant in _named_descendants(name_node)
                            if descendant.type == "identifier"
                        )
                elif item.type in {"function_declaration", "class_declaration"}:
                    name_node = item.child_by_field_name("name")
                    if name_node is not None:
                        names.add(_text(source, name_node))
        return frozenset(name for name in names if name)

    @staticmethod
    def _call_name(source: bytes, function: Any | None) -> tuple[str, bool]:
        if function is None:
            return "", False
        if function.type == "identifier":
            return _text(source, function), False
        if function.type in {"member_expression", "subscript_expression"}:
            obj = function.child_by_field_name("object")
            prop = function.child_by_field_name("property")
            return _text(source, prop), _text(source, obj) == "this"
        return "", False


JAVASCRIPT_TYPESCRIPT_ADAPTER = JavaScriptTypeScriptAdapter()
