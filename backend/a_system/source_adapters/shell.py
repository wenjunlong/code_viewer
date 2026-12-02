from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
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

SHELL_SUFFIXES = frozenset({".sh", ".bash", ".zsh"})
_STATIC_WORD = re.compile(r"[A-Za-z0-9_./:+@%=\[\]-]+\Z")
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_WRITE_REDIRECTS = (">>", ">|", "&>", ">")


def _text(source: bytes, node: Any | None) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _span(node: Any) -> SourceSpan:
    return SourceSpan(
        start_line=node.start_point.row + 1,
        start_col=node.start_point.column + 1,
        end_line=node.end_point.row + 1,
        end_col=node.end_point.column + 1,
        start_byte=node.start_byte,
        end_byte=node.end_byte,
    )


def _literal(value: str) -> str | None:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    if not value or not _STATIC_WORD.fullmatch(value):
        return None
    return value


def _variable_name(value: str) -> str | None:
    match = _VARIABLE_NAME.match(value)
    return match.group(0) if match else None


def _has_dynamic_shell(node: Any) -> bool:
    if node.type in {
        "arithmetic_expansion",
        "command_substitution",
        "expansion",
        "process_substitution",
        "simple_expansion",
    }:
        return True
    return any(_has_dynamic_shell(child) for child in node.named_children)


def _psql_sql_arguments(source: bytes, node: Any) -> list[tuple[Any, str | None]]:
    arguments = [
        child
        for index, child in enumerate(node.children)
        if node.field_name_for_child(index) == "argument"
    ]
    result: list[tuple[Any, str | None]] = []
    for index, argument in enumerate(arguments[:-1]):
        if _text(source, argument) not in {"-c", "--command"}:
            continue
        value = arguments[index + 1]
        raw_value = _text(source, value)
        if value.type not in {"raw_string", "string"}:
            continue
        if len(raw_value) < 2 or raw_value[0] != raw_value[-1] or raw_value[0] not in {"'", '"'}:
            continue
        raw_text = None if _has_dynamic_shell(value) else raw_value[1:-1]
        result.append((value, raw_text))
    return result


def _file_key(prefix: str, path: str) -> str:
    return f"{prefix}:file:{path}"


def _repository_target(
    current_path: str,
    target: str,
    repository_files: set[str],
) -> str | None:
    if target.startswith("/"):
        return None
    candidates = {
        posixpath.normpath(target).removeprefix("./"),
        posixpath.normpath(posixpath.join(posixpath.dirname(current_path), target)).removeprefix(
            "./"
        ),
    }
    matches = {
        candidate
        for candidate in candidates
        if candidate != ".."
        and not candidate.startswith("../")
        and candidate in repository_files
    }
    return next(iter(matches)) if len(matches) == 1 else None


@dataclass(frozen=True, slots=True)
class _Function:
    path: str
    name: str
    key: str


@dataclass(frozen=True, slots=True)
class _Command:
    path: str
    name: str
    arguments: tuple[str, ...]
    key: str
    owner_key: str
    evidence: EvidenceRef
    embedded_sql: tuple[tuple[int, str | None], ...] = ()


class ShellTreeSitterAdapter:
    key = "shell-tree-sitter"
    suffixes = SHELL_SUFFIXES
    suffix_languages = dict.fromkeys(SHELL_SUFFIXES, "shell")
    capabilities = (
        Capability("shell_syntax", "Shell syntax and conservative calls"),
        Capability("shell_data_flow", "Shell variables and file redirects"),
    )
    tools = (
        Tool(
            "tree-sitter-bash",
            "package:tree-sitter-bash",
            "Tree-sitter",
            10,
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
        try:
            import tree_sitter_bash
            from tree_sitter import Language, Parser
        except ImportError:
            result.limitations.append(
                "Tree-sitter Bash is not installed; Shell structure was not generated."
            )
            return result

        try:
            parser = Parser(Language(tree_sitter_bash.language()))
        except Exception as exc:
            result.limitations.append(
                f"Tree-sitter Bash initialization failed: {type(exc).__name__}"
            )
            return result

        prefix = f"repo:{stable_component(repository_name)}"
        repository_files = {path for path, _content in files}
        functions: dict[tuple[str, str], list[_Function]] = {}
        commands: list[_Command] = []
        variable_facts: dict[tuple[str, str], FactDraft] = {}
        known_relations: set[str] = set()

        def add_relation(draft: RelationDraft) -> None:
            if draft.relation_key not in known_relations:
                result.relations.append(draft)
                known_relations.add(draft.relation_key)

        for path, source in files:
            if posixpath.splitext(path.lower())[1] not in self.suffixes:
                continue
            try:
                tree = parser.parse(source)
            except Exception as exc:
                result.limitations.append(
                    f"Tree-sitter Bash failed for {path}: {type(exc).__name__}"
                )
                continue
            if tree.root_node.has_error:
                result.limitations.append(
                    f"Shell parse contains syntax errors in {path}; only valid nodes were retained."
                )

            script_key = _file_key(prefix, path)

            def ensure_variable(
                name: str,
                evidence: EvidenceRef,
                *,
                exported: bool,
                source_path: str = path,
            ) -> str:
                identity = (source_path, name)
                existing = variable_facts.get(identity)
                if existing is not None:
                    if exported:
                        existing.attributes["exported"] = True
                    return existing.stable_key
                key = (
                    f"{prefix}:shell:variable:{stable_component(source_path)}:"
                    f"{stable_component(name)}"
                )
                draft = FactDraft(
                    stable_key=key,
                    object_kind="shell_variable",
                    name=name,
                    qualified_name=f"{source_path}#{name}",
                    attributes={
                        "source_path": source_path,
                        "repository_name": repository_name,
                        "exported": exported,
                    },
                    evidence=evidence,
                )
                variable_facts[identity] = draft
                result.facts.append(draft)
                return key

            def visit(
                node: Any,
                owner_key: str,
                *,
                source_path: str = path,
                content: bytes = source,
                source_file_key: str = script_key,
            ) -> None:
                current_owner = owner_key
                if node.type == "function_definition":
                    name_node = node.child_by_field_name("name")
                    name = _literal(_text(content, name_node))
                    if name is not None:
                        key = (
                            f"{prefix}:shell:function:{stable_component(source_path)}:"
                            f"{stable_component(name)}"
                        )
                        evidence = EvidenceRef(source_path, name, _span(node))
                        result.facts.append(
                            FactDraft(
                                stable_key=key,
                                object_kind="shell_function",
                                name=name,
                                qualified_name=f"{source_path}#{name}",
                                attributes={
                                    "source_path": source_path,
                                    "repository_name": repository_name,
                                },
                                evidence=evidence,
                            )
                        )
                        record = _Function(source_path, name, key)
                        functions.setdefault((source_path, name), []).append(record)
                        add_relation(
                            RelationDraft(
                                relation_key("shell_declares", source_file_key, key),
                                "declares",
                                source_file_key,
                                key,
                                None,
                                "declared",
                                {"source": "tree-sitter-bash"},
                                evidence,
                            )
                        )
                        current_owner = key

                if node.type == "command":
                    name_node = node.child_by_field_name("name")
                    raw_name = _text(content, name_node).strip()
                    name = _literal(raw_name)
                    arguments = tuple(
                        _text(content, child).strip()
                        for child in node.named_children
                        if child != name_node
                        and child.type not in {"file_redirect", "variable_assignment"}
                    )
                    command_key = (
                        f"{prefix}:shell:command:{stable_component(source_path)}:{node.start_byte}"
                    )
                    evidence = EvidenceRef(
                        source_path, raw_name or "dynamic command", _span(node)
                    )
                    result.facts.append(
                        FactDraft(
                            stable_key=command_key,
                            object_kind="shell_command",
                            name=name or raw_name or "dynamic command",
                            qualified_name=f"{source_path}:{node.start_point.row + 1}",
                            attributes={
                                "command": raw_name,
                                "arguments": list(arguments),
                                "dynamic": name is None,
                                "source_path": source_path,
                                "repository_name": repository_name,
                            },
                            evidence=evidence,
                        )
                    )
                    add_relation(
                        RelationDraft(
                            relation_key("shell_contains", current_owner, command_key),
                            "contains",
                            current_owner,
                            command_key,
                            None,
                            "certain",
                            {"source": "tree-sitter-bash"},
                            evidence,
                        )
                    )
                    if name is not None:
                        embedded_sql = (
                            tuple(
                                (sql_node.start_byte, raw_text)
                                for sql_node, raw_text in _psql_sql_arguments(content, node)
                            )
                            if name == "psql"
                            else ()
                        )
                        commands.append(
                            _Command(
                                source_path,
                                name,
                                arguments,
                                command_key,
                                current_owner,
                                evidence,
                                embedded_sql,
                            )
                        )

                if node.type == "variable_assignment":
                    name_node = node.child_by_field_name("name")
                    name = _variable_name(_text(content, name_node))
                    if name is not None:
                        parent_text = _text(content, node.parent).lstrip() if node.parent else ""
                        exported = node.parent is not None and (
                            node.parent.type == "declaration_command"
                            and (
                                parent_text.startswith("export ")
                                or parent_text.startswith("declare -x ")
                            )
                        )
                        evidence = EvidenceRef(source_path, name, _span(node))
                        variable_key = ensure_variable(name, evidence, exported=exported)
                        add_relation(
                            RelationDraft(
                                relation_key(
                                    "shell_variable_write",
                                    current_owner,
                                    variable_key,
                                    str(node.start_byte),
                                ),
                                "shell_variable_write",
                                current_owner,
                                variable_key,
                                None,
                                "certain",
                                {"exported": exported, "source": "tree-sitter-bash"},
                                evidence,
                            )
                        )

                if node.type in {"simple_expansion", "expansion"}:
                    variable_node = next(
                        (child for child in node.named_children if child.type == "variable_name"),
                        None,
                    )
                    name = _variable_name(_text(content, variable_node))
                    if name is not None:
                        evidence = EvidenceRef(source_path, name, _span(node))
                        variable_key = ensure_variable(name, evidence, exported=False)
                        add_relation(
                            RelationDraft(
                                relation_key(
                                    "shell_variable_read",
                                    current_owner,
                                    variable_key,
                                    str(node.start_byte),
                                ),
                                "shell_variable_read",
                                current_owner,
                                variable_key,
                                None,
                                "certain",
                                {"source": "tree-sitter-bash"},
                                evidence,
                            )
                        )

                if node.type == "file_redirect":
                    destinations = [
                        child
                        for child in node.named_children
                        if child.type != "file_descriptor"
                    ]
                    for destination in destinations:
                        target = _literal(_text(content, destination))
                        if target is None or target.startswith("&"):
                            continue
                        operator = _text(content, node)[: destination.start_byte - node.start_byte]
                        operator = "".join(operator.split())
                        write = any(marker in operator for marker in _WRITE_REDIRECTS)
                        relation_kind = "shell_file_write" if write else "shell_file_read"
                        resolved = _repository_target(source_path, target, repository_files)
                        target_key = (
                            _file_key(prefix, resolved)
                            if resolved is not None and resolved in repository_files
                            else None
                        )
                        evidence = EvidenceRef(source_path, target, _span(node))
                        add_relation(
                            RelationDraft(
                                relation_key(
                                    relation_kind,
                                    current_owner,
                                    target,
                                    str(node.start_byte),
                                ),
                                relation_kind,
                                current_owner,
                                target_key,
                                None if target_key else target,
                                "certain" if target_key else "possible",
                                {"operator": operator, "source": "tree-sitter-bash"},
                                evidence,
                            )
                        )

                for child in node.named_children:
                    visit(child, current_owner)

            visit(tree.root_node, script_key)

        self._link_calls(
            result,
            commands,
            functions,
            repository_files,
            prefix,
            known_relations,
            repository_name,
        )
        return result

    @staticmethod
    def _link_calls(
        result: AdapterResult,
        commands: list[_Command],
        functions: dict[tuple[str, str], list[_Function]],
        repository_files: set[str],
        prefix: str,
        known_relations: set[str],
        repository_name: str,
    ) -> None:
        def add_relation(draft: RelationDraft) -> None:
            if draft.relation_key not in known_relations:
                result.relations.append(draft)
                known_relations.add(draft.relation_key)

        for command in commands:
            candidates = functions.get((command.path, command.name), [])
            if len(candidates) == 1:
                target = candidates[0]
                add_relation(
                    RelationDraft(
                        relation_key("shell_function_call", command.key, target.key),
                        "shell_function_call",
                        command.owner_key,
                        target.key,
                        None,
                        "possible",
                        {"command_key": command.key, "source": "tree-sitter-bash"},
                        command.evidence,
                    )
                )
                continue

            if not candidates:
                for position, raw_text in command.embedded_sql:
                    add_embedded_sql(
                        result,
                        repository_name=repository_name,
                        source_key=command.owner_key,
                        source_path=command.path,
                        evidence=command.evidence,
                        statement_kind="psql_command",
                        position=position,
                        raw_text=raw_text,
                    )

            script_target: str | None = None
            relation_kind = "shell_script_call"
            if command.name in {"source", "."} and command.arguments:
                script_target = _literal(command.arguments[0])
                relation_kind = "shell_source"
            elif command.name in {"bash", "sh", "zsh"} and command.arguments:
                candidate = _literal(command.arguments[0])
                if (
                    candidate is not None
                    and posixpath.splitext(candidate.lower())[1] in SHELL_SUFFIXES
                ):
                    script_target = candidate
            elif posixpath.splitext(command.name.lower())[1] in SHELL_SUFFIXES:
                script_target = command.name

            if script_target is not None:
                resolved = _repository_target(command.path, script_target, repository_files)
                target_key = (
                    _file_key(prefix, resolved)
                    if resolved is not None and resolved in repository_files
                    else None
                )
                add_relation(
                    RelationDraft(
                        relation_key(relation_kind, command.key, script_target),
                        relation_kind,
                        command.owner_key,
                        target_key,
                        None if target_key else script_target,
                        "possible" if target_key else "certain",
                        {"command_key": command.key, "source": "tree-sitter-bash"},
                        command.evidence,
                    )
                )
                continue

            add_relation(
                RelationDraft(
                    relation_key("shell_command_call", command.key, command.name),
                    "shell_command_call",
                    command.owner_key,
                    None,
                    command.name,
                    "possible",
                    {"command_key": command.key, "source": "tree-sitter-bash"},
                    command.evidence,
                )
            )


SHELL_ADAPTER = ShellTreeSitterAdapter()
