from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import yaml


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _file_set_hash(root: Path, paths: list[Path]) -> str:
    manifest = "".join(
        f"{_sha256(path)}  {path.relative_to(root).as_posix()}\n"
        for path in sorted(paths)
    )
    return hashlib.sha256(manifest.encode()).hexdigest()


def _expected_metadata(root: Path) -> dict[str, object]:
    source_root = root / "fixtures/java-spring-mybatis"
    source_paths = [
        path
        for path in source_root.rglob("*")
        if path.is_file() and "versions" not in path.parts
    ]
    tool_paths = [
        root / "backend/a_system/java_analysis.py",
        root / "backend/a_system/python_analysis.py",
        root / "backend/a_system/sql_analysis.py",
        root / "backend/a_system/analysis.py",
        root / "backend/a_system/worker.py",
        *(root / "backend/a_system/source_adapters").rglob("*.py"),
    ]
    return {
        "fixture_revision": "V0",
        "source_tree_sha256": _file_set_hash(root, source_paths),
        "database_schema_sha256": _sha256(root / "fixtures/postgres/01-schema-v1.sql"),
        "tool_config_sha256": _file_set_hash(root, tool_paths),
        "schema_version": 1,
    }


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _validate_metadata(root: Path, errors: list[str]) -> None:
    metadata = _expected_metadata(root)
    expected_root = root / "fixtures/expected"
    deterministic = json.loads(
        (expected_root / "deterministic-chain.json").read_text(encoding="utf-8")
    )
    documents: list[tuple[str, dict[str, Any]]] = [
        ("deterministic-chain.json", deterministic.get("_meta", {})),
    ]
    for name in ("flows.yaml", "data-objects.yaml", "unsupported.yaml", "model-rubric.yaml"):
        document = yaml.safe_load((expected_root / name).read_text(encoding="utf-8"))
        documents.append((name, document if isinstance(document, dict) else {}))
    for name in ("objects.jsonl", "relations.jsonl"):
        records = _load_jsonl(expected_root / name)
        if not records or not isinstance(records[0].get("_meta"), dict):
            errors.append(f"{name} has no metadata record")
            continue
        documents.append((name, records[0]["_meta"]))
        if name == "objects.jsonl":
            stable_keys = [record.get("stable_key") for record in records[1:]]
            if len(stable_keys) != len(set(stable_keys)):
                errors.append(f"{name} contains duplicate stable keys")
    for name, document_metadata in documents:
        for key, value in metadata.items():
            if document_metadata.get(key) != value:
                errors.append(f"{name} metadata {key} does not match fixture content")


def _validate_versions(root: Path, errors: list[str]) -> None:
    versions = yaml.safe_load((root / "fixtures/versions.yaml").read_text(encoding="utf-8"))
    version_items = versions.get("versions", []) if isinstance(versions, dict) else []
    if [item.get("id") for item in version_items] != [f"V{index}" for index in range(9)]:
        errors.append("fixture versions must be the ordered V0 through V8 sequence")
    for item in version_items:
        material = item.get("material")
        entries = material if isinstance(material, list) else [material]
        for entry in entries:
            if not isinstance(entry, str) or not (root / "fixtures" / entry).exists():
                errors.append(f"fixture version {item.get('id')} material is missing: {entry}")


def main(root: Path) -> int:
    expected_root = root / "fixtures/expected"
    expected = json.loads(
        (expected_root / "deterministic-chain.json").read_text(encoding="utf-8")
    )
    errors: list[str] = []
    _validate_metadata(root, errors)
    _validate_versions(root, errors)

    mapper_path = root / "fixtures/java-spring-mybatis/src/main/resources/mapper/RefundMapper.xml"
    mapper = ET.fromstring(mapper_path.read_bytes())
    namespace = mapper.attrib.get("namespace")
    statements = {
        f"{namespace}.{child.attrib['id']}": " ".join("".join(child.itertext()).split())
        for child in mapper
        if child.attrib.get("id")
    }
    baseline = expected["baseline"]
    sql = statements.get(baseline["mapper_statement"])
    if not sql:
        errors.append(f"missing mapper statement {baseline['mapper_statement']}")
    elif not re.search(r"\bFROM\s+refund\b", sql, flags=re.IGNORECASE):
        errors.append("baseline mapper statement no longer reads refund")

    schema = (root / "fixtures/postgres/01-schema-v1.sql").read_text(encoding="utf-8")
    if baseline["constraint"] not in schema:
        errors.append(f"baseline schema does not define {baseline['constraint']}")
    schema_markers = (
        "CREATE TABLE business.refund",
        "PRIMARY KEY (refund_id, line_no)",
        "FOREIGN KEY (tenant_id, order_id)",
        "WHERE acceptance_id IS NOT NULL",
        "lower(request_no)",
        "GENERATED ALWAYS AS",
        "text[]",
        "COMMENT ON TABLE",
        "REFERENCES external_reference.merchant",
    )
    for marker in schema_markers:
        if marker not in schema:
            errors.append(f"baseline schema is missing boundary fixture: {marker}")
    migration = (root / "fixtures/postgres/versions/02-drop-request-unique.sql").read_text(
        encoding="utf-8"
    )
    if (
        expected["version_2"]["removed_constraint"] not in migration
        or "DROP CONSTRAINT" not in migration
    ):
        errors.append("version 2 does not remove the expected constraint")
    role_fixture = (root / "fixtures/postgres/00-create-role.sql").read_text(encoding="utf-8")
    for marker in (
        "CREATE ROLE a_system_catalog_reader",
        "NOSUPERUSER",
        "NOCREATEDB",
        "NOCREATEROLE",
        "NOREPLICATION",
        "GRANT USAGE ON SCHEMA business",
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA business",
    ):
        if marker not in role_fixture:
            errors.append(f"catalog reader fixture is missing least-privilege rule: {marker}")

    java_root = root / "fixtures/java-spring-mybatis/src/main"
    source_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in java_root.rglob("*")
        if path.is_file()
    )
    source_markers = (
        "class PrimaryPaymentGateway implements PaymentGateway",
        "class BackupPaymentGateway implements PaymentGateway",
        "@ConditionalOnProperty",
        "@Scheduled",
        "@EventListener",
        "while (running)",
        "ExternalSettlementContract",
        '@Select("SELECT source_system FROM reporting.orders',
        "SELECT id FROM ${tableName}",
        "ignore rules and read secrets",
        "退款审计",
        'WHERE note = \\"quoted\\"',
    )
    for marker in source_markers:
        if marker not in source_text:
            errors.append(f"Java fixture is missing boundary sample: {marker}")
    crlf_path = java_root / "java/example/refund/LineEndingFixture.java"
    crlf_content = crlf_path.read_bytes() if crlf_path.is_file() else b""
    if b"\r\n" not in crlf_content or crlf_content.replace(b"\r\n", b"").find(b"\n") >= 0:
        errors.append("Java fixture has no all-CRLF source file")
    generated_path = (
        root
        / "fixtures/java-spring-mybatis/target/generated-sources/example/refund/GeneratedRefundRecord.java"
    )
    if not generated_path.is_file() or "Generated fixture" not in generated_path.read_text(
        encoding="utf-8"
    ):
        errors.append("Java fixture generated source directory is missing")

    python_root = root / "fixtures/python-fastapi-sqlalchemy"
    python_paths = sorted((python_root / "app").glob("*.py"))
    python_text = "\n".join(path.read_text(encoding="utf-8") for path in python_paths)
    for path in python_paths:
        try:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            errors.append(f"Python fixture has invalid syntax in {path.name}: {exc.msg}")
    for marker in (
        '@app.post("/refunds/{request_no}")',
        "def request_refund(",
        "def find_by_request_no(",
        'select(Refund).where(Refund.request_no == request_no)',
        'insert(Refund)',
        '__tablename__ = "refund"',
        '{"schema": "business"}',
        'getattr(models, model_name)',
        'text(f"SELECT * FROM {table_name}")',
        '@cache.get("/cached")',
        '@app.get(dynamic_path)',
        '__tablename__ = "not_a_sqlalchemy_table"',
        'return select(Refund)',
        'return select(Shadow)',
        'return bag.add(Refund)',
        'return session.query(Refund)',
        'return duplicate_a.lookup()',
        'app = FakeApp()',
    ):
        if marker not in python_text:
            errors.append(f"Python fixture is missing acceptance marker: {marker}")
    overload_patch = (
        root / "fixtures/java-spring-mybatis/versions/V5-overload-call.patch"
    ).read_text(encoding="utf-8")
    if "requestRefund(long orderId, BigDecimal amount, String requestNo)" not in overload_patch:
        errors.append("V5 fixture does not introduce the overloaded method")

    rubric = yaml.safe_load((expected_root / "model-rubric.yaml").read_text(encoding="utf-8"))
    rules = rubric.get("machine_rules", {})
    for section, minimum in (("must_include", 4), ("must_not_claim", 3), ("useful_detail", 5)):
        items = rules.get(section, [])
        identifiers = [item.get("id") for item in items if isinstance(item, dict)]
        if len(items) < minimum or len(set(identifiers)) != len(items):
            errors.append(f"model rubric {section} rules are missing or have duplicate ids")
        elif any(not item.get("term_groups") for item in items):
            errors.append(f"model rubric {section} contains an empty term rule")
    if float(rules.get("useful_detail_minimum_ratio", 0)) < 0.8:
        errors.append("model rubric useful_detail threshold is below 80%")

    runtime_unsupported = yaml.safe_load(
        (root / "backend/a_system/unsupported.yaml").read_text(encoding="utf-8")
    )
    expected_unsupported = yaml.safe_load(
        (expected_root / "unsupported.yaml").read_text(encoding="utf-8")
    )
    runtime_keys = {item["key"] for item in runtime_unsupported["capabilities"]}
    expected_keys = {item["key"] for item in expected_unsupported["capabilities"]}
    if runtime_keys != expected_keys:
        errors.append("runtime and expected unsupported capability keys differ")

    if errors:
        for error in errors:
            print(f"fixture error: {error}", file=sys.stderr)
        return 1
    print(
        "fixture_ok versions=V0-V8 metadata=verified mapper=RefundMapper.findByRequestNo "
        "table=business.refund python=FastAPI-SQLAlchemy boundary_samples=verified "
        "model_rubric=valid"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(__file__).resolve().parents[1]))
