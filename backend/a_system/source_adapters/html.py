from __future__ import annotations

from html import unescape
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

HTML_SUFFIXES = frozenset({".html", ".htm"})
IMPORTANT_ELEMENTS = frozenset({"form", "script", "link"})
EXTRACTED_ATTRIBUTES = frozenset({"id", "name", "action", "src", "href"})
_TEMPLATE_MARKERS = ("{{", "{%", "<%", "${")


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
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _tag_name(source: bytes, node: Any) -> str:
    name = node.child_by_field_name("name")
    if name is None:
        name = next((child for child in node.named_children if child.type == "tag_name"), None)
    return _text(source, name).strip().lower()


def _attribute(source: bytes, node: Any) -> tuple[str, str | None]:
    name_node = node.child_by_field_name("name")
    value_node = node.child_by_field_name("value")
    if name_node is None:
        name_node = next(
            (child for child in node.named_children if child.type == "attribute_name"), None
        )
    if value_node is None:
        value_node = next(
            (
                child
                for child in node.named_children
                if child is not name_node
                and child.type in {"attribute_value", "quoted_attribute_value"}
            ),
            None,
        )
    name = _text(source, name_node).strip().lower()
    if value_node is None:
        return name, None
    value = _text(source, value_node).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return name, unescape(value)


def _attributes(source: bytes, node: Any) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for child in node.named_children:
        if child.type != "attribute":
            continue
        name, value = _attribute(source, child)
        if name:
            result.setdefault(name, value)
    return result


def _static_reference(value: str | None) -> str | None:
    if value is None:
        return None
    target = value.strip()
    if not target or any(marker in target for marker in _TEMPLATE_MARKERS):
        return None
    return target


class HtmlAdapter:
    key = "html"
    suffixes = HTML_SUFFIXES
    suffix_languages = dict.fromkeys(HTML_SUFFIXES, "html")
    capabilities = (
        Capability("html_structure", "HTML documents and important elements"),
        Capability("html_references", "HTML form, script, and stylesheet references"),
    )
    tools = (
        Tool(
            key="tree-sitter-html",
            version_source="package:tree-sitter-html",
            limitation_marker="Tree-sitter HTML",
            order=15,
            signature_sources=("package:tree-sitter",),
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
            import tree_sitter_html
            from tree_sitter import Language, Parser
        except ImportError:
            result.limitations.append(
                "Tree-sitter HTML is not installed; HTML documents and references "
                "were not generated."
            )
            return result

        try:
            parser = Parser(Language(tree_sitter_html.language()))
        except Exception as exc:
            result.limitations.append(
                f"Tree-sitter HTML initialization failed: {type(exc).__name__}"
            )
            return result

        prefix = f"repo:{stable_component(repository_name)}"
        for path, content in files:
            if PurePosixPath(path).suffix.lower() not in self.suffixes:
                continue
            try:
                tree = parser.parse(content)
            except Exception as exc:
                result.limitations.append(
                    f"Tree-sitter HTML failed for {path}: {type(exc).__name__}"
                )
                continue
            root = tree.root_node
            if root.has_error:
                result.limitations.append(
                    f"Tree-sitter HTML recovered from syntax errors in {path}; "
                    "results may be incomplete."
                )
            self._add_document(result, prefix, repository_name, path, content, root)
        return result

    @staticmethod
    def _add_document(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        path: str,
        source: bytes,
        root: Any,
    ) -> None:
        encoded_path = stable_component(path)
        document_key = f"{prefix}:html:document:{encoded_path}"
        document_evidence = EvidenceRef(path, path, _span(root))
        result.facts.append(
            FactDraft(
                stable_key=document_key,
                object_kind="html_document",
                name=PurePosixPath(path).name,
                qualified_name=path,
                attributes={"source_path": path, "repository_name": repository_name},
                evidence=document_evidence,
            )
        )

        ordinals = {tag: 0 for tag in IMPORTANT_ELEMENTS}
        for node in _walk(root):
            if node.type not in {"start_tag", "self_closing_tag"}:
                continue
            tag = _tag_name(source, node)
            if tag not in IMPORTANT_ELEMENTS:
                continue
            ordinals[tag] += 1
            ordinal = ordinals[tag]
            attributes = _attributes(source, node)
            extracted = {
                name: value
                for name, value in attributes.items()
                if name in EXTRACTED_ATTRIBUTES and value is not None
            }
            element_key = f"{prefix}:html:{tag}:{encoded_path}:{ordinal}"
            label = extracted.get("id") or extracted.get("name") or f"{tag} {ordinal}"
            evidence = EvidenceRef(path, label, _span(node))
            result.facts.append(
                FactDraft(
                    stable_key=element_key,
                    object_kind=f"html_{tag}",
                    name=label,
                    qualified_name=f"{path}:{tag}[{ordinal}]",
                    attributes={
                        "tag": tag,
                        "source_path": path,
                        "repository_name": repository_name,
                        **extracted,
                    },
                    evidence=evidence,
                )
            )
            result.relations.append(
                RelationDraft(
                    relation_key("html_declares", document_key, element_key),
                    "declares",
                    document_key,
                    element_key,
                    None,
                    "declared",
                    {"source": "html", "tag": tag},
                    evidence,
                )
            )
            HtmlAdapter._add_reference(result, tag, element_key, attributes, evidence)

    @staticmethod
    def _add_reference(
        result: AdapterResult,
        tag: str,
        element_key: str,
        attributes: dict[str, str | None],
        evidence: EvidenceRef,
    ) -> None:
        relation_kind: str | None = None
        attribute_name: str | None = None
        if tag == "form":
            relation_kind, attribute_name = "html_form_action", "action"
        elif tag == "script":
            relation_kind, attribute_name = "html_script_reference", "src"
        elif tag == "link" and "stylesheet" in (attributes.get("rel") or "").lower().split():
            relation_kind, attribute_name = "html_stylesheet_reference", "href"
        if relation_kind is None or attribute_name is None:
            return
        target = _static_reference(attributes.get(attribute_name))
        if target is None:
            return
        result.relations.append(
            RelationDraft(
                relation_key(relation_kind, element_key, target),
                relation_kind,
                element_key,
                None,
                target,
                "declared",
                {"source": "html", "attribute": attribute_name, "target": target},
                evidence,
            )
        )


HTML_ADAPTER = HtmlAdapter()
