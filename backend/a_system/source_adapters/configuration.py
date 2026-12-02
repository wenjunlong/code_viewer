from __future__ import annotations

import configparser
import json
import tomllib
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from . import (
    AdapterResult,
    Capability,
    EvidenceRef,
    FactDraft,
    RelationDraft,
    Tool,
    relation_key,
    stable_component,
)

CONFIGURATION_SUFFIXES = frozenset(
    {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".properties"}
)
MAX_CONFIG_BYTES = 2_000_000
MAX_CONFIG_NODES_PER_FILE = 500
MAX_CONFIG_REFERENCES_PER_FILE = 500
REFERENCE_KEYS = frozenset({"include", "includes", "import", "imports", "path", "file", "schema"})
_TEMPLATE_MARKERS = ("{{", "{%", "<%", "${")


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    return "other"


def _reference_key(key: str) -> bool:
    normalized = key.lower().lstrip("$").replace("-", "_").rsplit(".", 1)[-1]
    return normalized in REFERENCE_KEYS or normalized.endswith(("_path", "_file", "_schema"))


def _reference_targets(key: str, value: Any) -> list[str]:
    if not _reference_key(key):
        return []
    values = value if isinstance(value, (list, tuple)) else [value]
    result: list[str] = []
    for item in values:
        if not isinstance(item, str):
            continue
        target = item.strip()
        if (
            not target
            or len(target) > 2_048
            or "\x00" in target
            or "\n" in target
            or "\r" in target
            or any(marker in target for marker in _TEMPLATE_MARKERS)
        ):
            continue
        result.append(target)
    return result


def _properties(text: str) -> tuple[dict[str, str], int]:
    result: dict[str, str] = {}
    skipped = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        positions = [
            position for delimiter in ("=", ":") if (position := line.find(delimiter)) >= 0
        ]
        if not positions:
            skipped += 1
            continue
        position = min(positions)
        key = line[:position].strip()
        if not key:
            skipped += 1
            continue
        result.setdefault(key, line[position + 1 :].strip())
    return result, skipped


def _parse(path: str, source: bytes) -> tuple[str, list[Any], list[str]]:
    suffix = PurePosixPath(path).suffix.lower()
    format_name = suffix.removeprefix(".")
    limitations: list[str] = []
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return format_name, [], [f"Configuration file {path} is not valid UTF-8."]
    try:
        if suffix == ".json":
            return format_name, [json.loads(text)], limitations
        if suffix in {".yaml", ".yml"}:
            try:
                import yaml
            except ImportError:
                return format_name, [], [f"PyYAML is not installed; {path} was not analyzed."]
            documents = list(yaml.safe_load_all(text))
            if len(documents) > 1:
                limitations.append(
                    f"YAML file {path} contains {len(documents)} documents; "
                    "documents were analyzed independently."
                )
            return format_name, documents, limitations
        if suffix == ".toml":
            return format_name, [tomllib.loads(text)], limitations
        if suffix in {".ini", ".cfg"}:
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            parser.optionxform = str
            parser.read_string(text)
            sections: dict[str, dict[str, str]] = {}
            if parser.defaults():
                sections[parser.default_section] = dict(parser.defaults())
            for section in parser.sections():
                sections[section] = dict(parser.items(section, raw=True))
            return format_name, [sections], limitations
        if suffix == ".properties":
            properties, skipped = _properties(text)
            if skipped:
                limitations.append(
                    f"Properties file {path} contained {skipped} unsupported lines; "
                    "only explicit key=value or key:value entries were analyzed."
                )
            return format_name, [properties], limitations
    except (configparser.Error, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        return format_name, [], [f"Configuration parsing failed for {path}: {type(exc).__name__}"]
    except Exception as exc:
        if suffix in {".yaml", ".yml"}:
            return (
                format_name,
                [],
                [f"Configuration parsing failed for {path}: {type(exc).__name__}"],
            )
        raise
    return format_name, [], [f"Configuration format is unsupported for {path}."]


class ConfigurationAdapter:
    key = "configuration"
    suffixes = CONFIGURATION_SUFFIXES
    suffix_languages = {
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".ini": "ini",
        ".cfg": "ini",
        ".properties": "properties",
    }
    capabilities = (
        Capability("configuration_structure", "Configuration documents, sections, and keys"),
        Capability("configuration_references", "Static configuration references"),
    )
    tools = (
        Tool(
            key="configuration-parser",
            version_source="application",
            limitation_marker="Configuration",
            order=25,
        ),
        Tool(
            key="pyyaml",
            version_source="package:PyYAML",
            limitation_marker="PyYAML",
            order=26,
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
            if PurePosixPath(path).suffix.lower() not in self.suffixes:
                continue
            if len(source) > MAX_CONFIG_BYTES:
                result.limitations.append(
                    f"Configuration file {path} exceeds {MAX_CONFIG_BYTES} bytes "
                    "and was not analyzed."
                )
                continue
            format_name, documents, limitations = _parse(path, source)
            result.limitations.extend(limitations)
            self._add_file(result, prefix, repository_name, path, format_name, documents)
        return result

    @staticmethod
    def _add_file(
        result: AdapterResult,
        prefix: str,
        repository_name: str,
        path: str,
        format_name: str,
        documents: list[Any],
    ) -> None:
        encoded_path = stable_component(path)
        document_key = f"{prefix}:config:document:{encoded_path}"
        evidence = EvidenceRef(path, path)
        facts: list[FactDraft] = []
        relations: list[RelationDraft] = []
        section_count = 0
        key_count = 0
        reference_count = 0
        truncated = False

        def add_contains(child_key: str, child_kind: str, child_evidence: EvidenceRef) -> None:
            relations.append(
                RelationDraft(
                    relation_key("config_contains", document_key, child_key),
                    "contains",
                    document_key,
                    child_key,
                    None,
                    "declared",
                    {"source": "configuration", "child_kind": child_kind},
                    child_evidence,
                )
            )

        def add_key(document_index: int, section: str | None, key: str, value: Any) -> bool:
            nonlocal key_count, reference_count, truncated
            if len(facts) >= MAX_CONFIG_NODES_PER_FILE:
                truncated = True
                return False
            section_component = stable_component(section) if section is not None else "_root"
            key_component = stable_component(key)
            fact_key = (
                f"{prefix}:config:key:{encoded_path}:{document_index}:"
                f"{section_component}:{key_component}"
            )
            label = f"{section}.{key}" if section is not None else key
            key_evidence = EvidenceRef(path, label)
            attributes: dict[str, Any] = {
                "key": key,
                "value_type": _value_type(value),
                "source_path": path,
                "repository_name": repository_name,
                "document_index": document_index,
            }
            if section is not None:
                attributes["section"] = section
            facts.append(
                FactDraft(
                    stable_key=fact_key,
                    object_kind="config_key",
                    name=key,
                    qualified_name=f"{path}#{label}",
                    attributes=attributes,
                    evidence=key_evidence,
                )
            )
            key_count += 1
            add_contains(fact_key, "config_key", key_evidence)
            for target in _reference_targets(key, value):
                if reference_count >= MAX_CONFIG_REFERENCES_PER_FILE:
                    truncated = True
                    break
                relations.append(
                    RelationDraft(
                        relation_key("config_reference", fact_key, target),
                        "config_reference",
                        fact_key,
                        None,
                        target,
                        "declared",
                        {"source": "configuration", "key": key},
                        key_evidence,
                    )
                )
                reference_count += 1
            return True

        for document_index, document in enumerate(documents):
            if not isinstance(document, Mapping):
                continue
            for raw_key, value in document.items():
                if not isinstance(raw_key, str):
                    continue
                if isinstance(value, Mapping):
                    if len(facts) >= MAX_CONFIG_NODES_PER_FILE:
                        truncated = True
                        break
                    section_key = (
                        f"{prefix}:config:section:{encoded_path}:{document_index}:"
                        f"{stable_component(raw_key)}"
                    )
                    section_evidence = EvidenceRef(path, raw_key)
                    facts.append(
                        FactDraft(
                            stable_key=section_key,
                            object_kind="config_section",
                            name=raw_key,
                            qualified_name=f"{path}#{raw_key}",
                            attributes={
                                "section": raw_key,
                                "key_count": len(value),
                                "source_path": path,
                                "repository_name": repository_name,
                                "document_index": document_index,
                            },
                            evidence=section_evidence,
                        )
                    )
                    section_count += 1
                    add_contains(section_key, "config_section", section_evidence)
                    for raw_child_key, child_value in value.items():
                        if not isinstance(raw_child_key, str):
                            continue
                        if not add_key(document_index, raw_key, raw_child_key, child_value):
                            break
                elif not add_key(document_index, None, raw_key, value):
                    break
            if truncated:
                break

        result.facts.append(
            FactDraft(
                stable_key=document_key,
                object_kind="config_document",
                name=PurePosixPath(path).name,
                qualified_name=path,
                attributes={
                    "format": format_name,
                    "document_count": len(documents),
                    "section_count": section_count,
                    "key_count": key_count,
                    "reference_count": reference_count,
                    "truncated": truncated,
                    "source_path": path,
                    "repository_name": repository_name,
                },
                evidence=evidence,
            )
        )
        result.facts.extend(facts)
        result.relations.extend(relations)
        if truncated:
            result.limitations.append(
                f"Configuration file {path} exceeded the per-file extraction limit; "
                "remaining sections, keys, or references were omitted."
            )


CONFIGURATION_ADAPTER = ConfigurationAdapter()
