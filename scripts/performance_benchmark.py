#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
JAVA_FILE_COUNT = 1_000
JAVA_LINES_PER_FILE = 100
METHODS_PER_FILE = 29
CALLS_PER_FILE = 150
TABLE_COUNT = 300
COLUMN_COUNT = 5_000
CONSTRAINT_INDEX_COUNT = 1_500
FLOW_COUNT = 20
CORE_OBJECT_COUNT = 50
MANIFEST_NAME = "benchmark-manifest.json"


class BenchmarkError(RuntimeError):
    pass


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode()


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _payload_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.name != MANIFEST_NAME
    )


def _tree_hash(root: Path) -> str:
    entries = b"".join(
        f"{_sha256(path.read_bytes())}  {path.relative_to(root).as_posix()}\n".encode()
        for path in _payload_files(root)
    )
    return _sha256(entries)


def _java_source(index: int) -> str:
    class_name = f"Benchmark{index:04d}"
    lines = [
        "package benchmark.generated;",
        "",
        f"public final class {class_name} {{",
        "    private int helper(int value) { return value + 1; }",
    ]
    for method_index in range(28):
        call_count = 6 if method_index < 10 else 5
        expression = " + ".join("helper(value)" for _ in range(call_count))
        lines.append(
            f"    public int operation{method_index:02d}(int value) {{ return {expression}; }}"
        )
    while len(lines) < JAVA_LINES_PER_FILE - 1:
        lines.append(f"    // deterministic benchmark padding {len(lines):03d}")
    lines.append("}")
    if len(lines) != JAVA_LINES_PER_FILE:
        raise AssertionError("generated Java source has an unexpected line count")
    return "\n".join(lines) + "\n"


def _pom() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>benchmark</groupId>
  <artifactId>a-system-performance-benchmark</artifactId>
  <version>1.0.0</version>
  <properties><maven.compiler.release>17</maven.compiler.release></properties>
</project>
"""


def _mapper_xml() -> str:
    root = ET.Element("mapper", {"namespace": "benchmark.generated.BenchmarkMapper"})
    for index in range(TABLE_COUNT):
        statement = ET.SubElement(
            root,
            "select",
            {"id": f"readTable{index:03d}", "resultType": "map"},
        )
        statement.text = f"SELECT id, value_001 FROM benchmark.table_{index:03d} WHERE id = #{{id}}"
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        root, encoding="unicode"
    ) + "\n"


def _schema_sql() -> str:
    statements = ["CREATE SCHEMA IF NOT EXISTS benchmark;", ""]
    remaining_extra_columns = COLUMN_COUNT - TABLE_COUNT * 16
    for table_index in range(TABLE_COUNT):
        column_count = 17 if table_index < remaining_extra_columns else 16
        columns = ["    id bigint NOT NULL"]
        columns.extend(
            f"    value_{column_index:03d} text"
            for column_index in range(1, column_count)
        )
        columns.extend(
            [
                f"    CONSTRAINT table_{table_index:03d}_pk PRIMARY KEY (id)",
                f"    CONSTRAINT table_{table_index:03d}_id_nonnegative CHECK (id >= 0)",
                f"    CONSTRAINT table_{table_index:03d}_value_present CHECK (value_001 IS NOT NULL)",
            ]
        )
        statements.append(
            f"CREATE TABLE benchmark.table_{table_index:03d} (\n"
            + ",\n".join(columns)
            + "\n);"
        )
        statements.append(
            f"CREATE INDEX table_{table_index:03d}_value_001_idx "
            f"ON benchmark.table_{table_index:03d} (value_001);"
        )
        statements.append(
            f"CREATE INDEX table_{table_index:03d}_value_002_idx "
            f"ON benchmark.table_{table_index:03d} (value_002);"
        )
        statements.append("")
    return "\n".join(statements)


def _spec() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "major_flows": [
            {
                "id": f"flow-{index + 1:02d}",
                "entrypoint": f"benchmark.generated.Benchmark{index:04d}#operation00(int)",
                "table": f"benchmark.table_{index:03d}",
            }
            for index in range(FLOW_COUNT)
        ],
        "core_objects": [
            {
                "id": f"object-{index + 1:02d}",
                "java_type": f"benchmark.generated.Benchmark{index:04d}",
                "table": f"benchmark.table_{index:03d}",
            }
            for index in range(CORE_OBJECT_COUNT)
        ],
    }


def _expected_counts() -> dict[str, int]:
    return {
        "java_lines": JAVA_FILE_COUNT * JAVA_LINES_PER_FILE,
        "source_files": JAVA_FILE_COUNT,
        "code_symbols": JAVA_FILE_COUNT * (1 + METHODS_PER_FILE),
        "tool_relations": JAVA_FILE_COUNT * CALLS_PER_FILE,
        "tables": TABLE_COUNT,
        "columns": COLUMN_COUNT,
        "constraints_indexes": CONSTRAINT_INDEX_COUNT,
        "major_flows": FLOW_COUNT,
        "core_objects": CORE_OBJECT_COUNT,
    }


def _candidate_digest(value: str, name: str, lengths: tuple[int, ...]) -> str:
    if len(value) not in lengths or re.fullmatch(r"[0-9a-f]+", value) is None:
        raise BenchmarkError(f"{name} must be a lowercase hexadecimal digest")
    return value


def generate(output: Path, *, source_revision: str, build_digest: str) -> dict[str, Any]:
    if output.exists():
        if output.is_symlink() or not output.is_dir():
            raise BenchmarkError("output must be a directory and must not be a symlink")
        if any(output.iterdir()):
            raise BenchmarkError("output directory must be empty")
    else:
        output.mkdir(parents=True)
    source_root = output / "java/src/main/java/benchmark/generated"
    mapper_root = output / "java/src/main/resources/mapper"
    postgres_root = output / "postgres"
    source_root.mkdir(parents=True)
    mapper_root.mkdir(parents=True)
    postgres_root.mkdir(parents=True)
    (output / "java/pom.xml").write_text(_pom(), encoding="utf-8")
    for index in range(JAVA_FILE_COUNT):
        (source_root / f"Benchmark{index:04d}.java").write_text(
            _java_source(index), encoding="utf-8", newline="\n"
        )
    (mapper_root / "BenchmarkMapper.xml").write_text(
        _mapper_xml(), encoding="utf-8", newline="\n"
    )
    (postgres_root / "schema.sql").write_text(
        _schema_sql(), encoding="utf-8", newline="\n"
    )
    (output / "benchmark-spec.json").write_bytes(_json_bytes(_spec()))
    content_sha256 = _tree_hash(output)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "generator": "scripts/performance_benchmark.py",
        "source_revision": _candidate_digest(
            source_revision, "source_revision", (40, 64)
        ),
        "build_digest": _candidate_digest(build_digest, "build_digest", (64,)),
        "content_sha256": content_sha256,
        "benchmark": _expected_counts(),
        "payload_file_count": len(_payload_files(output)),
    }
    (output / MANIFEST_NAME).write_bytes(_json_bytes(manifest))
    return manifest


def _load_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkError(f"invalid JSON: {path}") from exc
    if not isinstance(value, dict):
        raise BenchmarkError(f"JSON document must contain an object: {path}")
    return value


def _verify_java(root: Path) -> tuple[int, int, int, int]:
    try:
        from a_system.java_analysis import analyze_java
    except ImportError as exc:
        raise BenchmarkError("backend Java analyzer dependencies are required") from exc
    files = sorted((root / "java/src/main/java").rglob("*.java"))
    line_count = 0
    symbol_count = 0
    relation_count = 0
    for path in files:
        payload = path.read_bytes()
        if b"\r" in payload:
            raise BenchmarkError(f"Java source is not LF-normalized: {path}")
        line_count += len(payload.splitlines())
        result = analyze_java(payload)
        if result.status != "complete":
            raise BenchmarkError(f"Java analyzer did not complete for {path}: {result.status}")
        symbol_count += len(result.declarations)
        relation_count += sum(len(item.calls) for item in result.declarations)
    return len(files), line_count, symbol_count, relation_count


def _verify_database(root: Path) -> tuple[int, int, int]:
    schema = (root / "postgres/schema.sql").read_text(encoding="utf-8")
    table_blocks = re.findall(
        r"CREATE TABLE (benchmark\.table_\d{3}) \(\n(.*?)\n\);",
        schema,
        flags=re.DOTALL,
    )
    if len({name for name, _ in table_blocks}) != len(table_blocks):
        raise BenchmarkError("database schema contains duplicate table names")
    columns = 0
    constraints = 0
    for _, block in table_blocks:
        entries = [line.strip().rstrip(",") for line in block.splitlines() if line.strip()]
        columns += sum(not entry.startswith("CONSTRAINT ") for entry in entries)
        constraints += sum(entry.startswith("CONSTRAINT ") for entry in entries)
    indexes = len(re.findall(r"^CREATE INDEX ", schema, flags=re.MULTILINE))
    return len(table_blocks), columns, constraints + indexes


def _verify_mapper(root: Path) -> None:
    mapper_path = root / "java/src/main/resources/mapper/BenchmarkMapper.xml"
    try:
        mapper = ET.fromstring(mapper_path.read_bytes())
    except (OSError, ET.ParseError) as exc:
        raise BenchmarkError("benchmark MyBatis mapper is invalid") from exc
    if mapper.tag != "mapper" or mapper.attrib.get("namespace") != (
        "benchmark.generated.BenchmarkMapper"
    ):
        raise BenchmarkError("benchmark MyBatis namespace is invalid")
    statements = [child for child in mapper if child.tag == "select"]
    identifiers = [statement.attrib.get("id") for statement in statements]
    if len(statements) != TABLE_COUNT or len(set(identifiers)) != TABLE_COUNT:
        raise BenchmarkError("benchmark MyBatis statement set is incomplete")
    referenced_tables = {
        match.group(1)
        for statement in statements
        if (match := re.search(r"\bFROM\s+(benchmark\.table_\d{3})\b", statement.text or ""))
    }
    if referenced_tables != {
        f"benchmark.table_{index:03d}" for index in range(TABLE_COUNT)
    }:
        raise BenchmarkError("benchmark MyBatis statements do not cover every table")


def _verify_spec(root: Path, spec: dict[str, Any]) -> tuple[int, int]:
    flows = spec.get("major_flows")
    objects = spec.get("core_objects")
    if not isinstance(flows, list) or not isinstance(objects, list):
        raise BenchmarkError("benchmark spec lists are missing")
    schema = (root / "postgres/schema.sql").read_text(encoding="utf-8")
    source_names = {
        f"benchmark.generated.{path.stem}"
        for path in (root / "java/src/main/java/benchmark/generated").glob("*.java")
    }
    for collection, expected_prefix in ((flows, "flow-"), (objects, "object-")):
        identifiers = [item.get("id") for item in collection if isinstance(item, dict)]
        if len(identifiers) != len(collection) or len(set(identifiers)) != len(collection):
            raise BenchmarkError("benchmark spec identifiers are missing or duplicated")
        if any(not str(identifier).startswith(expected_prefix) for identifier in identifiers):
            raise BenchmarkError("benchmark spec identifier prefix is invalid")
    for item in flows:
        table = item.get("table")
        entrypoint = item.get("entrypoint")
        owner = entrypoint.split("#", 1)[0] if isinstance(entrypoint, str) else ""
        if owner not in source_names or not str(entrypoint).endswith("#operation00(int)"):
            raise BenchmarkError("benchmark flow references a missing Java entrypoint")
        if not isinstance(table, str) or f"CREATE TABLE {table} " not in schema:
            raise BenchmarkError("benchmark flow references a missing table")
    for item in objects:
        table = item.get("table")
        if item.get("java_type") not in source_names:
            raise BenchmarkError("benchmark object references a missing Java type")
        if not isinstance(table, str) or f"CREATE TABLE {table} " not in schema:
            raise BenchmarkError("benchmark object references a missing table")
    return len(flows), len(objects)


def verify(root: Path) -> dict[str, Any]:
    if root.is_symlink() or not root.is_dir():
        raise BenchmarkError("benchmark root must be a directory and must not be a symlink")
    manifest = _load_object(root / MANIFEST_NAME)
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise BenchmarkError("unsupported benchmark manifest schema")
    if manifest.get("generator") != "scripts/performance_benchmark.py":
        raise BenchmarkError("unexpected benchmark generator")
    _candidate_digest(str(manifest.get("source_revision", "")), "source_revision", (40, 64))
    _candidate_digest(str(manifest.get("build_digest", "")), "build_digest", (64,))
    if manifest.get("payload_file_count") != len(_payload_files(root)):
        raise BenchmarkError("benchmark payload file count differs")
    if manifest.get("content_sha256") != _tree_hash(root):
        raise BenchmarkError("benchmark payload tree hash differs")
    source_files, java_lines, symbols, relations = _verify_java(root)
    tables, columns, constraints_indexes = _verify_database(root)
    _verify_mapper(root)
    spec = _load_object(root / "benchmark-spec.json")
    flow_count, object_count = _verify_spec(root, spec)
    counts = {
        "java_lines": java_lines,
        "source_files": source_files,
        "code_symbols": symbols,
        "tool_relations": relations,
        "tables": tables,
        "columns": columns,
        "constraints_indexes": constraints_indexes,
        "major_flows": flow_count,
        "core_objects": object_count,
    }
    if counts != _expected_counts():
        raise BenchmarkError(
            f"benchmark counts differ: actual={counts!r} expected={_expected_counts()!r}"
        )
    if manifest.get("benchmark") != counts:
        raise BenchmarkError("benchmark manifest counts differ from verified content")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or verify the fixed P5 benchmark")
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate_parser = subparsers.add_parser("generate")
    generate_parser.add_argument("output", type=Path)
    generate_parser.add_argument("--source-revision", required=True)
    generate_parser.add_argument("--build-digest", required=True)
    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "generate":
            manifest = generate(
                args.output.resolve(),
                source_revision=args.source_revision,
                build_digest=args.build_digest,
            )
        else:
            manifest = verify(args.root.resolve())
        print(json.dumps(manifest, sort_keys=True))
        return 0
    except (BenchmarkError, OSError, ValueError) as exc:
        print(f"performance benchmark failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
