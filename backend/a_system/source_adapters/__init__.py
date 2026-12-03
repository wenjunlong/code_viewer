from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote


def require_zh_user_text(value: str, field: str) -> str:
    text = value.strip()
    if not text or re.search(r"[\u4e00-\u9fff]", text) is None:
        raise ValueError(f"{field} must contain Chinese user-facing text")
    return text


def localized_diagnostic(value: str) -> str:
    text = value.strip()
    if re.search(r"[\u4e00-\u9fff]", text) is not None:
        return text
    return f"原始技术诊断：{text}"


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def stable_component(value: str) -> str:
    return quote(value, safe="")


def relation_key(kind: str, *parts: str) -> str:
    return f"{kind}:{canonical_hash(list(parts))}"


@dataclass(frozen=True, slots=True)
class SourceSpan:
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    start_byte: int
    end_byte: int


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    path: str
    label: str
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class FactDraft:
    stable_key: str
    object_kind: str
    name: str
    qualified_name: str | None
    attributes: dict[str, Any]
    evidence: EvidenceRef


@dataclass(frozen=True, slots=True)
class RelationDraft:
    relation_key: str
    relation_kind: str
    from_key: str
    to_key: str | None
    unresolved_target: str | None
    certainty: str
    attributes: dict[str, Any]
    evidence: EvidenceRef


@dataclass(slots=True)
class FlowNodeDraft:
    id: int
    kind: str
    title: str
    summary: str
    order: int
    certainty: str
    evidence: list[EvidenceRef]
    inputs: list[dict[str, Any]] = field(default_factory=list)
    outputs: list[dict[str, Any]] = field(default_factory=list)
    sql_statement_key: str | None = None


@dataclass(frozen=True, slots=True)
class FlowLinkDraft:
    from_id: int
    to_id: int
    kind: str
    label: str | None
    certainty: str


@dataclass(slots=True)
class FlowDraft:
    entry_fact_key: str
    title: str
    summary: str
    entry_kind: str
    nodes: list[FlowNodeDraft]
    links: list[FlowLinkDraft]
    evidence: list[EvidenceRef]
    purpose: str | None = None
    completion_meaning: str | None = None
    understanding_status: str = "missing"


@dataclass(frozen=True, slots=True)
class Capability:
    key: str
    title: str
    summary: str = "available"


@dataclass(frozen=True, slots=True)
class Tool:
    key: str
    version_source: str
    limitation_marker: str | None = None
    order: int = 100
    signature_sources: tuple[str, ...] = ()


@dataclass(slots=True)
class AdapterResult:
    facts: list[FactDraft] = field(default_factory=list)
    relations: list[RelationDraft] = field(default_factory=list)
    flows: list[FlowDraft] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    data_accesses: int = 0


class SourceAdapter(Protocol):
    key: str
    suffixes: frozenset[str]
    suffix_languages: dict[str, str]
    capabilities: tuple[Capability, ...]
    tools: tuple[Tool, ...]

    def analyze(
        self,
        *,
        repository_name: str,
        files: tuple[tuple[str, bytes], ...],
    ) -> AdapterResult: ...


def adapters() -> tuple[SourceAdapter, ...]:
    from .registry import builtin_registry

    return builtin_registry().adapters
