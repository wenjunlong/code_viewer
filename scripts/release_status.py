from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPOSITORY_ROOT / "docs" / "schemas" / "release-status.schema.json"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
REVISION_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
COMMON_PROVENANCE = ("source_revision", "build_digest", "fixture_hash", "tool_config_hash")
MODEL_GATES = {"G08", "G09", "G11b"}


def _schema_contract() -> tuple[set[str], set[str], set[str]]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    gate_schema = schema["$defs"]["gate"]
    return (
        set(gate_schema["properties"]["gate_id"]["enum"]),
        set(gate_schema["properties"]["status"]["enum"]),
        set(gate_schema["required"]),
    )


REQUIRED_GATE_IDS, ALLOWED_STATUSES, REQUIRED_GATE_FIELDS = _schema_contract()
REQUIRED_MANIFEST_FIELDS = {"schema_version", "generated_at", "candidate", "gates"}
REQUIRED_CANDIDATE_FIELDS = {
    "source_revision",
    "build_digest",
    "fixture_hash",
    "tool_config_hash",
    "model_config_hash",
}


def _date_time(value: Any, field: str, errors: list[str], *, nullable: bool) -> datetime | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        errors.append(f"{field} must be an RFC 3339 date-time")
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        errors.append(f"{field} must be an RFC 3339 date-time")
        return None
    if parsed.tzinfo is None:
        errors.append(f"{field} must include a timezone")
        return None
    return parsed.astimezone(UTC)


def _non_empty(value: Any, field: str, errors: list[str], *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field} must be a non-empty string")


def _hash(value: Any, field: str, errors: list[str], *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str) or HASH_PATTERN.fullmatch(value) is None:
        errors.append(f"{field} must be a lowercase SHA-256 hex digest")


def _revision(value: Any, field: str, errors: list[str]) -> None:
    if not isinstance(value, str) or REVISION_PATTERN.fullmatch(value) is None:
        errors.append(f"{field} must be a full Git SHA-1 or source-tree SHA-256")


def _evidence_file(manifest_path: Path, relative_path: str) -> Path | None:
    candidate = (manifest_path.parent / relative_path).resolve()
    try:
        candidate.relative_to(manifest_path.parent.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def aggregate(manifest_path: Path, *, now: datetime | None = None) -> tuple[dict[str, Any], int]:
    errors: list[str] = []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = {"status": "invalid", "manifest": str(manifest_path), "errors": [str(exc)]}
        return result, 1
    if not isinstance(manifest, dict):
        return {"status": "invalid", "errors": ["manifest must be a JSON object"]}, 1
    extra_manifest = set(manifest) - REQUIRED_MANIFEST_FIELDS
    if extra_manifest:
        errors.append(f"manifest has unknown fields: {sorted(extra_manifest)}")
    if manifest.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    _date_time(manifest.get("generated_at"), "generated_at", errors, nullable=False)

    candidate = manifest.get("candidate")
    if not isinstance(candidate, dict):
        errors.append("candidate must be an object")
        candidate = {}
    missing_candidate = REQUIRED_CANDIDATE_FIELDS - set(candidate)
    if missing_candidate:
        errors.append(f"candidate is missing fields: {sorted(missing_candidate)}")
    extra_candidate = set(candidate) - REQUIRED_CANDIDATE_FIELDS
    if extra_candidate:
        errors.append(f"candidate has unknown fields: {sorted(extra_candidate)}")
    _revision(candidate.get("source_revision"), "candidate.source_revision", errors)
    for field in ("build_digest", "fixture_hash", "tool_config_hash"):
        _hash(candidate.get(field), f"candidate.{field}", errors)
    _hash(candidate.get("model_config_hash"), "candidate.model_config_hash", errors, nullable=True)

    gates = manifest.get("gates")
    if not isinstance(gates, list):
        errors.append("gates must be an array")
        gates = []
    identifiers = [gate.get("gate_id") for gate in gates if isinstance(gate, dict)]
    duplicates = sorted({gate_id for gate_id in identifiers if identifiers.count(gate_id) > 1})
    missing = sorted(REQUIRED_GATE_IDS - set(identifiers))
    unknown = sorted({str(gate_id) for gate_id in identifiers if gate_id not in REQUIRED_GATE_IDS})
    if duplicates:
        errors.append(f"duplicate gates: {duplicates}")
    if missing:
        errors.append(f"missing gates: {missing}")
    if unknown:
        errors.append(f"unknown gates: {unknown}")

    checked_at = (now or datetime.now(UTC)).astimezone(UTC)
    summaries: list[dict[str, Any]] = []
    for index, gate in enumerate(gates):
        if not isinstance(gate, dict):
            errors.append(f"gates[{index}] must be an object")
            continue
        gate_id = str(gate.get("gate_id", f"index-{index}"))
        prefix = f"gate {gate_id}"
        missing_fields = REQUIRED_GATE_FIELDS - set(gate)
        if missing_fields:
            errors.append(f"{prefix} is missing fields: {sorted(missing_fields)}")
        extra_fields = set(gate) - REQUIRED_GATE_FIELDS
        if extra_fields:
            errors.append(f"{prefix} has unknown fields: {sorted(extra_fields)}")
        for field in ("requirement", "command", "environment", "owner", "scope"):
            _non_empty(gate.get(field), f"{prefix}.{field}", errors)
        status = gate.get("status")
        if status not in ALLOWED_STATUSES:
            errors.append(f"{prefix}.status is invalid")
            status = "failed"
        for field in COMMON_PROVENANCE:
            if field == "source_revision":
                _revision(gate.get(field), f"{prefix}.{field}", errors)
            else:
                _hash(gate.get(field), f"{prefix}.{field}", errors)
            if candidate.get(field) != gate.get(field):
                errors.append(f"{prefix}.{field} does not match candidate")
        _hash(gate.get("model_config_hash"), f"{prefix}.model_config_hash", errors, nullable=True)
        if gate_id in MODEL_GATES:
            if candidate.get("model_config_hash") is None and status == "passed":
                errors.append(f"{prefix} passed without a frozen model_config_hash")
            if candidate.get("model_config_hash") != gate.get("model_config_hash"):
                errors.append(f"{prefix}.model_config_hash does not match candidate")

        executed_at = _date_time(
            gate.get("executed_at"), f"{prefix}.executed_at", errors, nullable=True
        )
        valid_until = _date_time(
            gate.get("valid_until"), f"{prefix}.valid_until", errors, nullable=True
        )
        _date_time(gate.get("provide_by"), f"{prefix}.provide_by", errors, nullable=True)
        tool_versions = gate.get("tool_versions")
        if not isinstance(tool_versions, dict) or not tool_versions or any(
            not isinstance(key, str)
            or not key
            or not isinstance(value, str)
            or not value
            for key, value in tool_versions.items()
        ):
            errors.append(f"{prefix}.tool_versions must map names to non-empty versions")
        _non_empty(gate.get("input_or_secret"), f"{prefix}.input_or_secret", errors, nullable=True)
        _non_empty(gate.get("blocked_by"), f"{prefix}.blocked_by", errors, nullable=True)

        effective_status = status
        gate_issues: list[str] = []
        evidence_path = gate.get("evidence_path")
        evidence_sha256 = gate.get("evidence_sha256")
        if (evidence_path is None) != (evidence_sha256 is None):
            errors.append(f"{prefix} must set evidence_path and evidence_sha256 together")
        if evidence_sha256 is not None:
            _hash(evidence_sha256, f"{prefix}.evidence_sha256", errors)
        if status == "passed":
            if str(gate.get("environment", "")).strip().casefold() == "not assigned":
                errors.append(f"{prefix} passed without an assigned environment")
                effective_status = "failed"
            if gate.get("blocked_by") is not None:
                errors.append(f"{prefix} passed with blocked_by set")
            if executed_at is None or valid_until is None:
                errors.append(f"{prefix} passed without execution and validity timestamps")
                effective_status = "failed"
            elif executed_at > checked_at or valid_until <= executed_at:
                errors.append(f"{prefix} has an invalid evidence time window")
                effective_status = "failed"
            elif valid_until <= checked_at:
                effective_status = "expired"
                gate_issues.append("evidence validity has expired")
            if not isinstance(evidence_path, str) or not evidence_path:
                errors.append(f"{prefix} passed without evidence")
                effective_status = "failed"
            else:
                evidence = _evidence_file(manifest_path, evidence_path)
                if evidence is None:
                    effective_status = "failed"
                    gate_issues.append("evidence path is missing or outside the manifest directory")
                elif isinstance(evidence_sha256, str):
                    actual_hash = hashlib.sha256(evidence.read_bytes()).hexdigest()
                    if actual_hash != evidence_sha256:
                        effective_status = "failed"
                        gate_issues.append("evidence SHA-256 does not match")
        elif status in {"blocked", "not-run"} and gate.get("blocked_by") is None:
            errors.append(f"{prefix} {status} without blocked_by")

        summaries.append(
            {
                "gate_id": gate_id,
                "declared_status": status,
                "effective_status": effective_status,
                "issues": gate_issues,
            }
        )

    if errors or len(summaries) != len(REQUIRED_GATE_IDS):
        overall = "invalid"
    elif all(item["effective_status"] == "passed" for item in summaries):
        overall = "passed"
    else:
        overall = "not-passed"
    result = {
        "status": overall,
        "manifest": str(manifest_path),
        "checked_at": checked_at.isoformat(),
        "gate_count": len(summaries),
        "gates": summaries,
        "errors": errors,
    }
    return result, 0 if overall == "passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate A System fail-closed release gates")
    parser.add_argument("manifest", type=Path, help="release status JSON manifest")
    parser.add_argument("--report", type=Path, help="optional JSON output report")
    arguments = parser.parse_args()
    result, exit_code = aggregate(arguments.manifest.resolve())
    rendered = json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if arguments.report is not None:
        arguments.report.parent.mkdir(parents=True, exist_ok=True)
        arguments.report.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
