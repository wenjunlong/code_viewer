from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from argparse import Namespace
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from release_status import MODEL_GATES, REQUIRED_GATE_IDS, aggregate
from release_status_init import GATES

HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
REVISION_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
PROVENANCE_FIELDS = (
    "source_revision",
    "build_digest",
    "fixture_hash",
    "tool_config_hash",
    "model_config_hash",
)
ATTESTATION_FIELDS = {
    "schema_version",
    "kind",
    "gate_id",
    "status",
    "candidate",
    "command",
    "environment",
    "tool_versions",
    "executed_at",
    "source",
    "subject",
}
WORKFLOW_SOURCE_FIELDS = {
    "producer_workflow",
    "producer_run_id",
    "evidence_workflow",
    "evidence_run_id",
    "evidence_artifact",
}
LOCAL_SOURCE_FIELDS = {
    "kind",
    "invocation_id",
    "run_manifest",
    "run_manifest_sha256",
    "evidence_artifact",
}
INVOCATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SUBJECT_FIELDS = {"path", "sha256"}
RUN_FILE_FIELDS = {"path", "sha256"}
RUN_ENTRY_FIELDS = {
    "gate_id",
    "command",
    "exit_code",
    "started_at",
    "finished_at",
    "stdout",
    "stderr",
    "subject",
    "dependencies",
}
RUN_MANIFEST_FIELDS = {
    "schema_version",
    "kind",
    "invocation_id",
    "candidate",
    "environment",
    "tool_versions",
    "started_at",
    "finished_at",
    "gates",
}
PERFORMANCE_GATE_SCENARIOS = {
    "G11a": "initial-deterministic",
    "G11b": "initial-model",
    "G11c": "small-update",
    "G11d": "constraint-update",
    "G11e": "page-read",
    "G11f": "evidence-read",
    "G11g": "publication",
    "G11h": "worker-takeover",
    "G11i": "background-availability",
    "G11j": "retained-capacity",
}
REPOSITORY_DECISION_GATES = {"G01", "G02", "G03", "G04", "G05", "G06", "G07", "G08"}


class ProducerError(ValueError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_file(root: Path, value: str) -> tuple[str, Path]:
    relative = PurePosixPath(value)
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ProducerError("evidence path must be a normalized relative POSIX path")
    path = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ProducerError("evidence path must not contain symbolic links")
    if not path.is_file():
        raise ProducerError("evidence path must identify a regular file")
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise ProducerError("evidence path escapes the manifest directory") from exc
    return relative.as_posix(), path


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProducerError(f"could not read release manifest: {exc}") from exc
    result, _ = aggregate(path)
    if result["status"] == "invalid":
        raise ProducerError("release manifest is invalid: " + "; ".join(result["errors"]))
    if not isinstance(value, dict):
        raise ProducerError("release manifest must be an object")
    return value


def _timestamp(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ProducerError(f"{field} must be an RFC 3339 date-time") from exc
    if parsed.tzinfo is None:
        raise ProducerError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _tool_versions(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        name, separator, version = value.partition("=")
        if not separator or not name.strip() or not version.strip() or name in result:
            raise ProducerError("each --tool-version must be a unique non-empty NAME=VERSION")
        result[name] = version
    if not result:
        raise ProducerError("at least one --tool-version is required")
    return result


def _provenance(arguments: argparse.Namespace) -> dict[str, str | None]:
    model_hash = None if arguments.model_config_hash == "none" else arguments.model_config_hash
    values: dict[str, str | None] = {
        "source_revision": arguments.source_revision,
        "build_digest": arguments.build_digest,
        "fixture_hash": arguments.fixture_hash,
        "tool_config_hash": arguments.tool_config_hash,
        "model_config_hash": model_hash,
    }
    if REVISION_PATTERN.fullmatch(arguments.source_revision) is None:
        raise ProducerError("source revision must be a full Git SHA-1 or source-tree SHA-256")
    for field in ("build_digest", "fixture_hash", "tool_config_hash"):
        if HASH_PATTERN.fullmatch(str(values[field])) is None:
            raise ProducerError(f"{field} must be a lowercase SHA-256 digest")
    if model_hash is not None and HASH_PATTERN.fullmatch(model_hash) is None:
        raise ProducerError("model_config_hash must be 'none' or a lowercase SHA-256 digest")
    return values


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _validate_model_rubric_report(report: Any) -> list[str]:
    errors: list[str] = []
    required = {
        "schema_version",
        "started_at",
        "finished_at",
        "provider_endpoint_sha256",
        "model",
        "configuration",
        "configuration_sha256",
        "rubric_sha256",
        "runs",
        "automated_pass",
    }
    if not isinstance(report, dict) or set(report) != required:
        return ["model rubric report has missing or unknown fields"]
    if report.get("schema_version") != 1 or report.get("automated_pass") is not True:
        errors.append("model rubric report did not pass automatically")
    try:
        started_at = _timestamp(str(report.get("started_at", "")), "model.started_at")
        finished_at = _timestamp(str(report.get("finished_at", "")), "model.finished_at")
        if finished_at < started_at:
            errors.append("model rubric report finished before it started")
    except ProducerError as exc:
        errors.append(str(exc))
    configuration = report.get("configuration")
    if not isinstance(configuration, dict):
        errors.append("model rubric configuration is invalid")
    elif (
        _canonical_hash(configuration) != report.get("configuration_sha256")
        or configuration.get("provider_endpoint_sha256") != report.get("provider_endpoint_sha256")
        or configuration.get("model") != report.get("model")
    ):
        errors.append("model rubric configuration identity or hash differs")
    for field in ("provider_endpoint_sha256", "configuration_sha256", "rubric_sha256"):
        if not isinstance(report.get(field), str) or HASH_PATTERN.fullmatch(report[field]) is None:
            errors.append(f"model rubric {field} is invalid")
    if not isinstance(report.get("model"), str) or not report["model"].strip():
        errors.append("model rubric model is missing")
    runs = report.get("runs")
    if not isinstance(runs, list) or len(runs) != 3:
        errors.append("model rubric requires exactly three runs")
        return errors
    for index, run in enumerate(runs, start=1):
        if not isinstance(run, dict) or run.get("run") != index or run.get("passed") is not True:
            errors.append(f"model rubric run {index} did not pass")
            continue
        statuses = run.get("model_run_statuses")
        count = run.get("model_run_count")
        structured = run.get("structured")
        if (
            not isinstance(count, int)
            or isinstance(count, bool)
            or count <= 0
            or not isinstance(statuses, list)
            or len(statuses) != count
            or any(status != "succeeded" for status in statuses)
        ):
            errors.append(f"model rubric run {index} has unsuccessful model calls")
        if (
            not isinstance(run.get("must_include"), dict)
            or not run["must_include"]
            or not all(value is True for value in run["must_include"].values())
            or run.get("must_not_claim_violations") != {}
            or not isinstance(run.get("required_navigation"), dict)
            or not run["required_navigation"]
            or not all(value is True for value in run["required_navigation"].values())
            or not isinstance(run.get("useful_detail_ratio"), (int, float))
            or isinstance(run.get("useful_detail_ratio"), bool)
            or run["useful_detail_ratio"] < 0.8
        ):
            errors.append(f"model rubric run {index} failed machine rules")
        if (
            not isinstance(structured, dict)
            or not all(
                isinstance(structured.get(field), int)
                and not isinstance(structured.get(field), bool)
                and structured[field] > 0
                for field in ("claim_count", "supported_claim_count", "distinct_evidence_count")
            )
            or not isinstance(structured.get("result_sha256"), list)
            or not structured["result_sha256"]
            or any(
                not isinstance(value, str) or HASH_PATTERN.fullmatch(value) is None
                for value in structured["result_sha256"]
            )
        ):
            errors.append(f"model rubric run {index} has invalid structured evidence metrics")
    return errors


def _validate_run_file(
    manifest_root: Path, value: object, label: str
) -> tuple[str, Path, str]:
    if not isinstance(value, dict) or set(value) != RUN_FILE_FIELDS:
        raise ProducerError(f"local run {label} declaration is invalid")
    digest = value.get("sha256")
    if not isinstance(digest, str) or HASH_PATTERN.fullmatch(digest) is None:
        raise ProducerError(f"local run {label} hash is invalid")
    relative, path = _relative_file(manifest_root, str(value.get("path", "")))
    if _sha256(path) != digest:
        raise ProducerError(f"local run {label} hash does not match")
    return relative, path, digest


def _validate_local_run(
    manifest_root: Path,
    source: dict[str, Any],
    *,
    gate_id: str,
    candidate: dict[str, Any],
    subject_relative: str,
    subject_hash: str,
    dependencies: list[tuple[str, Path, str]],
    environment: str,
    tool_versions: dict[str, str],
) -> list[tuple[str, Path, str]]:
    manifest_relative, manifest_path = _relative_file(
        manifest_root, str(source.get("run_manifest", ""))
    )
    manifest_hash = source.get("run_manifest_sha256")
    if (
        not isinstance(manifest_hash, str)
        or HASH_PATTERN.fullmatch(manifest_hash) is None
        or _sha256(manifest_path) != manifest_hash
    ):
        raise ProducerError("local run manifest hash does not match")
    try:
        run = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProducerError("local run manifest is invalid JSON") from exc
    if not isinstance(run, dict) or set(run) != RUN_MANIFEST_FIELDS:
        raise ProducerError("local run manifest has missing or unknown fields")
    if (
        run.get("schema_version") != 1
        or run.get("kind") != "local-release-run"
        or run.get("invocation_id") != source["invocation_id"]
        or run.get("candidate") != candidate
        or not isinstance(run.get("environment"), str)
        or not run["environment"].strip()
        or not isinstance(run.get("tool_versions"), dict)
        or not run["tool_versions"]
        or run.get("environment") != environment
        or run.get("tool_versions") != tool_versions
    ):
        raise ProducerError("local run manifest identity is invalid")
    run_started = _timestamp(str(run.get("started_at", "")), "local_run.started_at")
    run_finished = _timestamp(str(run.get("finished_at", "")), "local_run.finished_at")
    if run_finished < run_started or run_finished > datetime.now(UTC):
        raise ProducerError("local run timestamp order is invalid")
    entries = run.get("gates")
    if (
        not isinstance(entries, list)
        or not entries
        or any(not isinstance(item, dict) or set(item) != RUN_ENTRY_FIELDS for item in entries)
    ):
        raise ProducerError("local run gate list is invalid")
    gate_ids = [item.get("gate_id") for item in entries]
    if (
        any(not isinstance(item, str) or item not in GATES for item in gate_ids)
        or len(gate_ids) != len(set(gate_ids))
    ):
        raise ProducerError("local run has unknown or duplicate gate entries")
    matches = [entry for entry in entries if isinstance(entry, dict) and entry.get("gate_id") == gate_id]
    if len(matches) != 1:
        raise ProducerError("local run has no unique complete gate entry")
    entry = matches[0]
    if entry.get("command") != GATES[gate_id][1] or entry.get("exit_code") != 0:
        raise ProducerError("local run gate command did not pass policy")
    gate_started = _timestamp(str(entry.get("started_at", "")), "local_run.gate.started_at")
    gate_finished = _timestamp(str(entry.get("finished_at", "")), "local_run.gate.finished_at")
    if not (run_started <= gate_started <= gate_finished <= run_finished):
        raise ProducerError("local run gate timestamp order is invalid")
    files = [(manifest_relative, manifest_path, manifest_hash)]
    files.append(_validate_run_file(manifest_root, entry.get("stdout"), "stdout"))
    files.append(_validate_run_file(manifest_root, entry.get("stderr"), "stderr"))
    recorded_subject = entry.get("subject")
    if recorded_subject != {"path": subject_relative, "sha256": subject_hash}:
        raise ProducerError("local run subject differs from the attested subject")
    recorded_dependencies = entry.get("dependencies")
    expected_dependencies = [
        {"path": relative, "sha256": digest} for relative, _path, digest in dependencies
    ]
    if recorded_dependencies != expected_dependencies:
        raise ProducerError("local run transitive dependencies differ from the subject")
    return files


def _validate_attestation(
    manifest_root: Path,
    attestation_path: Path,
    *,
    gate_id: str,
    candidate: dict[str, Any],
) -> tuple[dict[str, Any], str, Path, str, list[tuple[str, Path, str]]]:
    try:
        attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProducerError("gate evidence must be an automated attestation JSON object") from exc
    if not isinstance(attestation, dict) or set(attestation) != ATTESTATION_FIELDS:
        raise ProducerError("gate attestation has missing or unknown fields")
    if (
        attestation.get("schema_version") != 1
        or attestation.get("kind") != "automated-gate-attestation"
        or attestation.get("gate_id") != gate_id
        or attestation.get("status") != "passed"
    ):
        raise ProducerError("gate attestation identity or status is invalid")
    if attestation.get("candidate") != candidate:
        raise ProducerError("gate attestation candidate does not match the release candidate")
    expected_command = GATES[gate_id][1]
    if attestation.get("command") != expected_command:
        raise ProducerError("gate attestation command does not match the gate policy")
    environment = attestation.get("environment")
    if not isinstance(environment, str) or not environment.strip() or environment.casefold() == "not assigned":
        raise ProducerError("gate attestation environment is invalid")
    tool_versions = attestation.get("tool_versions")
    if not isinstance(tool_versions, dict) or not tool_versions or any(
        not isinstance(name, str)
        or not name
        or not isinstance(version, str)
        or not version
        for name, version in tool_versions.items()
    ):
        raise ProducerError("gate attestation tool_versions are invalid")
    _timestamp(str(attestation.get("executed_at", "")), "attestation.executed_at")
    source = attestation.get("source")
    if not isinstance(source, dict) or set(source) not in (
        WORKFLOW_SOURCE_FIELDS,
        LOCAL_SOURCE_FIELDS,
    ):
        raise ProducerError("gate attestation source has missing or unknown fields")
    if set(source) == WORKFLOW_SOURCE_FIELDS:
        if (
            source.get("producer_workflow") != ".github/workflows/release-evidence.yml"
            or not isinstance(source.get("producer_run_id"), int)
            or isinstance(source.get("producer_run_id"), bool)
            or source["producer_run_id"] <= 0
            or not isinstance(source.get("evidence_run_id"), int)
            or isinstance(source.get("evidence_run_id"), bool)
            or source["evidence_run_id"] <= 0
            or not isinstance(source.get("evidence_workflow"), str)
            or not source["evidence_workflow"].startswith(".github/workflows/")
            or not isinstance(source.get("evidence_artifact"), str)
            or not source["evidence_artifact"].strip()
        ):
            raise ProducerError("gate attestation is not bound to automated workflow evidence")
        provenance_mode = "workflow"
    else:
        if (
            len(str(candidate.get("source_revision", ""))) != 64
            or source.get("kind") != "local-automated"
            or not isinstance(source.get("invocation_id"), str)
            or INVOCATION_ID_PATTERN.fullmatch(source["invocation_id"]) is None
            or not isinstance(source.get("run_manifest"), str)
            or not source["run_manifest"].strip()
            or not isinstance(source.get("run_manifest_sha256"), str)
            or HASH_PATTERN.fullmatch(source["run_manifest_sha256"]) is None
            or not isinstance(source.get("evidence_artifact"), str)
            or not source["evidence_artifact"].strip()
        ):
            raise ProducerError("gate attestation has invalid local automated provenance")
        provenance_mode = "local"
    subject = attestation.get("subject")
    if not isinstance(subject, dict) or set(subject) != SUBJECT_FIELDS:
        raise ProducerError("gate attestation subject has missing or unknown fields")
    if not isinstance(subject.get("path"), str):
        raise ProducerError("gate attestation subject path is invalid")
    subject_hash = subject.get("sha256")
    if not isinstance(subject_hash, str) or HASH_PATTERN.fullmatch(subject_hash) is None:
        raise ProducerError("gate attestation subject SHA-256 is invalid")
    subject_relative, subject_path = _relative_file(manifest_root, subject.get("path"))
    if subject_path == attestation_path:
        raise ProducerError("gate attestation cannot attest itself")
    if _sha256(subject_path) != subject_hash:
        raise ProducerError("gate attestation subject SHA-256 does not match")
    _validate_gate_subject(gate_id, subject_path, candidate)
    dependencies = _subject_dependencies(gate_id, subject_path, manifest_root)
    provenance_files: list[tuple[str, Path, str]] = []
    if provenance_mode == "local":
        provenance_files = _validate_local_run(
            manifest_root,
            source,
            gate_id=gate_id,
            candidate=candidate,
            subject_relative=subject_relative,
            subject_hash=subject_hash,
            dependencies=dependencies,
            environment=environment,
            tool_versions=tool_versions,
        )
    return attestation, subject_relative, subject_path, provenance_mode, provenance_files


def _validate_gate_subject(
    gate_id: str, subject_path: Path, candidate: dict[str, Any]
) -> None:
    if gate_id in REPOSITORY_DECISION_GATES:
        from repository_gate_decision import DecisionError, validate

        try:
            validate(
                subject_path,
                gate_id=gate_id,
                source_revision=candidate["source_revision"],
                build_digest=candidate["build_digest"],
            )
        except DecisionError as exc:
            raise ProducerError(f"{gate_id} repository decision failed policy: {exc}") from exc
        return
    if gate_id == "G09":
        try:
            report = json.loads(subject_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ProducerError("G09 subject must be a model rubric report") from exc
        errors = _validate_model_rubric_report(report)
        if report.get("configuration_sha256") != candidate.get("model_config_hash"):
            errors.append("model report configuration differs from the release candidate")
        if errors:
            raise ProducerError("G09 model report failed policy: " + "; ".join(errors))
        return
    scenario = PERFORMANCE_GATE_SCENARIOS.get(gate_id)
    if scenario is None:
        return
    from performance_acceptance import (
        RUN_FIELDS,
        _run_passed,
        _validate_metadata,
        _validate_run,
    )

    try:
        report = json.loads(subject_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProducerError(f"{gate_id} subject must be a performance report") from exc
    required_fields = {
        "schema_version",
        "scenario",
        "status",
        "executed_at",
        "source_revision",
        "build_digest",
        "target",
        "benchmark",
        "environment_evidence_sha256",
        "workload_manifest_sha256",
        "runner",
        "run_count",
        "raw_runs_sha256",
        "raw_runs",
        "summary",
    }
    if gate_id == "G11b":
        required_fields.add("model_config_hash")
    if not isinstance(report, dict) or set(report) != required_fields:
        raise ProducerError(f"{gate_id} performance report has missing or unknown fields")
    if (
        report.get("schema_version") != 1
        or report.get("scenario") != scenario
        or report.get("status") != "passed"
        or report.get("source_revision") != candidate["source_revision"]
        or report.get("build_digest") != candidate["build_digest"]
    ):
        raise ProducerError(f"{gate_id} performance report identity or status is invalid")
    if gate_id == "G11b" and report.get("model_config_hash") != candidate.get(
        "model_config_hash"
    ):
        raise ProducerError("G11b performance model configuration differs from the release candidate")
    for field in ("environment_evidence_sha256", "workload_manifest_sha256"):
        if not isinstance(report.get(field), str) or HASH_PATTERN.fullmatch(report[field]) is None:
            raise ProducerError(f"{gate_id} performance {field} is invalid")
    try:
        _validate_metadata(
            {
                "source_revision": report["source_revision"],
                "build_digest": report["build_digest"],
                "target": report["target"],
                "benchmark": report["benchmark"],
            }
        )
        _timestamp(str(report["executed_at"]), "performance.executed_at")
    except (TypeError, ValueError) as exc:
        raise ProducerError(f"{gate_id} performance metadata is invalid: {exc}") from exc
    if (
        not isinstance(report.get("runner"), str)
        or not report["runner"]
        or not isinstance(report.get("raw_runs_sha256"), str)
        or HASH_PATTERN.fullmatch(report["raw_runs_sha256"]) is None
    ):
        raise ProducerError(f"{gate_id} performance runner or hash is invalid")
    runs = report.get("raw_runs")
    if not isinstance(runs, list) or len(runs) < 5 or report.get("run_count") != len(runs):
        raise ProducerError(f"{gate_id} performance report requires at least five runs")
    normalized_runs: list[dict[str, Any]] = []
    try:
        for run in runs:
            if not isinstance(run, dict):
                raise TypeError("run must be an object")
            normalized_runs.append(_validate_run(scenario, run))
    except (TypeError, ValueError) as exc:
        raise ProducerError(f"{gate_id} performance run is invalid: {exc}") from exc
    canonical = json.dumps(normalized_runs, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != report.get("raw_runs_sha256"):
        raise ProducerError(f"{gate_id} performance raw_runs_sha256 does not match")
    if not all(_run_passed(scenario, run) for run in normalized_runs):
        raise ProducerError(f"{gate_id} performance threshold did not pass")
    for index, (declared, normalized) in enumerate(
        zip(runs, normalized_runs, strict=True), start=1
    ):
        relative = PurePosixPath(declared["raw_evidence_path"])
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise ProducerError(f"{gate_id} raw evidence path is invalid")
        raw_path = subject_path.parent.joinpath(*relative.parts)
        if raw_path.is_symlink() or not raw_path.is_file() or _sha256(raw_path) != declared["raw_evidence_sha256"]:
            raise ProducerError(f"{gate_id} raw evidence {index} is missing or changed")
        try:
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ProducerError(f"{gate_id} raw evidence {index} is invalid") from exc
        expected_binding = {
            "scenario": scenario,
            "run_index": index,
            "source_revision": report["source_revision"],
            "build_digest": report["build_digest"],
            "environment_evidence_sha256": report["environment_evidence_sha256"],
            "workload_manifest_sha256": report["workload_manifest_sha256"],
        }
        if gate_id == "G11b":
            expected_binding["model_config_hash"] = report["model_config_hash"]
        if not isinstance(raw, dict) or any(raw.get(key) != value for key, value in expected_binding.items()):
            raise ProducerError(f"{gate_id} raw evidence {index} binding differs")
        if raw.get("normalized_result") != {
            field: normalized[field] for field in RUN_FIELDS[scenario]
        }:
            raise ProducerError(f"{gate_id} raw evidence {index} result differs")


def _subject_dependencies(
    gate_id: str, subject_path: Path, manifest_root: Path
) -> list[tuple[str, Path, str]]:
    if gate_id not in REPOSITORY_DECISION_GATES | set(PERFORMANCE_GATE_SCENARIOS):
        return []
    report = json.loads(subject_path.read_text(encoding="utf-8"))
    result: list[tuple[str, Path, str]] = []
    if gate_id in PERFORMANCE_GATE_SCENARIOS:
        declarations = [
            {"path": run["raw_evidence_path"], "sha256": run["raw_evidence_sha256"]}
            for run in report["raw_runs"]
        ]
    else:
        declarations = report["evidence"]
    for artifact in declarations:
        value = artifact["path"]
        relative = PurePosixPath(value)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise ProducerError(f"{gate_id} dependency path must be a normalized relative POSIX path")
        path = subject_path.parent.joinpath(*relative.parts)
        try:
            root_relative = path.resolve(strict=True).relative_to(manifest_root.resolve(strict=True))
        except (OSError, ValueError) as exc:
            raise ProducerError(f"{gate_id} dependency escapes the release workspace") from exc
        current = subject_path.parent
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ProducerError(f"{gate_id} dependency path must not contain symbolic links")
        expected_hash = artifact["sha256"]
        if not path.is_file() or _sha256(path) != expected_hash:
            raise ProducerError(f"{gate_id} referenced dependency is missing or changed")
        result.append((root_relative.as_posix(), path, expected_hash))
    return result


def _local_image_provenance_files(
    descriptor: Path, image: dict[str, Any]
) -> list[tuple[str, Path, str]]:
    if image.get("producer_kind") != "local-automated":
        return []
    manifest_relative, manifest = _relative_file(
        descriptor.parent, str(image.get("build_manifest", ""))
    )
    manifest_hash = str(image.get("build_manifest_sha256", ""))
    if _sha256(manifest) != manifest_hash:
        raise ProducerError("local image build manifest changed while packaging")
    try:
        value = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProducerError("local image build manifest is invalid JSON") from exc
    steps = value.get("steps") if isinstance(value, dict) else None
    if not isinstance(steps, list):
        raise ProducerError("local image build manifest has no steps")
    files = [(manifest_relative, manifest, manifest_hash)]
    manifest_parent = PurePosixPath(manifest_relative).parent
    for step in steps:
        if not isinstance(step, dict):
            raise ProducerError("local image build step is invalid")
        for stream in ("stdout", "stderr"):
            declaration = step.get(stream)
            if not isinstance(declaration, dict):
                raise ProducerError("local image build log declaration is invalid")
            combined = (manifest_parent / str(declaration.get("path", ""))).as_posix()
            relative, path = _relative_file(descriptor.parent, combined)
            digest = declaration.get("sha256")
            if not isinstance(digest, str) or _sha256(path) != digest:
                raise ProducerError("local image build log changed while packaging")
            files.append((relative, path, digest))
    return files


@contextmanager
def _manifest_lock(path: Path):
    lock_path = path.with_name(path.name + ".lock")
    descriptor: int | None = None
    deadline = time.monotonic() + 10
    try:
        while descriptor is None:
            try:
                descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise ProducerError("another manifest update is still in progress")
                time.sleep(0.05)
        os.write(descriptor, f"pid={os.getpid()}\n".encode("ascii"))
        os.fsync(descriptor)
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
            lock_path.unlink(missing_ok=True)


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, ensure_ascii=True, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        directory_descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def update(arguments: argparse.Namespace) -> dict[str, Any]:
    manifest_path = arguments.manifest.resolve(strict=True)
    with _manifest_lock(manifest_path):
        value = _read_manifest(manifest_path)
        provenance = _provenance(arguments)
        if value["candidate"] != provenance:
            raise ProducerError("provided provenance does not match the frozen release candidate")
        gate = next((item for item in value["gates"] if item["gate_id"] == arguments.gate), None)
        if gate is None:
            raise ProducerError("gate is not present in the manifest")
        if gate["status"] == "passed":
            raise ProducerError("gate is already passed; refusing overwrite or downgrade")
        if arguments.environment.strip().casefold() == "not assigned" or not arguments.environment.strip():
            raise ProducerError("environment must identify the real execution environment")
        executed_at = _timestamp(arguments.executed_at, "executed_at")
        valid_until = _timestamp(arguments.valid_until, "valid_until")
        now = datetime.now(UTC)
        if executed_at > now or valid_until <= executed_at or valid_until <= now:
            raise ProducerError("evidence timestamps must describe a completed, currently valid execution")
        evidence_path, evidence = _relative_file(manifest_path.parent, arguments.evidence)
        actual_hash = _sha256(evidence)
        if actual_hash != arguments.evidence_sha256:
            raise ProducerError("evidence SHA-256 does not match the evidence file")
        (
            attestation,
            _subject_relative,
            _subject_path,
            _provenance_mode,
            _provenance_files,
        ) = _validate_attestation(
            manifest_path.parent,
            evidence,
            gate_id=arguments.gate,
            candidate=provenance,
        )
        if (
            attestation["environment"].strip() != arguments.environment.strip()
            or attestation["tool_versions"] != _tool_versions(arguments.tool_version)
            or _timestamp(attestation["executed_at"], "attestation.executed_at") != executed_at
        ):
            raise ProducerError("CLI execution metadata differs from the automated attestation")
        if arguments.gate in MODEL_GATES and provenance["model_config_hash"] is None:
            raise ProducerError("model-related gate requires a frozen model_config_hash")
        gate.update(
            {
                "status": "passed",
                **provenance,
                "environment": arguments.environment.strip(),
                "executed_at": executed_at.isoformat(),
                "valid_until": valid_until.isoformat(),
                "tool_versions": _tool_versions(arguments.tool_version),
                "evidence_path": evidence_path,
                "evidence_sha256": actual_hash,
                "blocked_by": None,
            }
        )
        value["generated_at"] = now.isoformat()
        _atomic_write(manifest_path, value)
    return {"gate_id": arguments.gate, "manifest": str(manifest_path), "status": "passed"}


def package(arguments: argparse.Namespace) -> dict[str, Any]:
    manifest_path = arguments.manifest.resolve(strict=True)
    output = arguments.output.resolve()
    if output.exists():
        raise ProducerError("package output already exists; refusing overwrite")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        with _manifest_lock(manifest_path):
            value = _read_manifest(manifest_path)
            result, exit_code = aggregate(manifest_path)
            if exit_code != 0 or result["status"] != "passed":
                raise ProducerError("only a complete 19-gate passed manifest can be packaged")
            shutil.copyfile(manifest_path, staging / "release-status.json")
            copied: set[str] = set()
            provenance_modes: set[str] = set()
            local_invocation_ids: set[str] = set()
            for gate in value["gates"]:
                relative, source = _relative_file(manifest_path.parent, gate["evidence_path"])
                if _sha256(source) != gate["evidence_sha256"]:
                    raise ProducerError(f"{gate['gate_id']} evidence changed while packaging")
                if relative not in copied:
                    destination = staging.joinpath(*PurePosixPath(relative).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)
                    if _sha256(destination) != gate["evidence_sha256"]:
                        raise ProducerError(f"{gate['gate_id']} packaged evidence hash mismatch")
                    copied.add(relative)
                (
                    attestation,
                    subject_relative,
                    subject,
                    provenance_mode,
                    provenance_files,
                ) = _validate_attestation(
                    manifest_path.parent,
                    source,
                    gate_id=gate["gate_id"],
                    candidate=value["candidate"],
                )
                provenance_modes.add(provenance_mode)
                if provenance_mode == "local":
                    local_invocation_ids.add(attestation["source"]["invocation_id"])
                for provenance_relative, provenance_path, provenance_hash in provenance_files:
                    if provenance_relative in copied:
                        continue
                    destination = staging.joinpath(*PurePosixPath(provenance_relative).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(provenance_path, destination)
                    if _sha256(destination) != provenance_hash:
                        raise ProducerError("packaged local run evidence hash mismatch")
                    copied.add(provenance_relative)
                if subject_relative not in copied:
                    destination = staging.joinpath(*PurePosixPath(subject_relative).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(subject, destination)
                    if _sha256(destination) != _sha256(subject):
                        raise ProducerError(f"{gate['gate_id']} packaged subject hash mismatch")
                    copied.add(subject_relative)
                for dependency_relative, dependency, dependency_hash in _subject_dependencies(
                    gate["gate_id"], subject, manifest_path.parent
                ):
                    if dependency_relative in copied:
                        continue
                    destination = staging.joinpath(*PurePosixPath(dependency_relative).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dependency, destination)
                    if _sha256(destination) != dependency_hash:
                        raise ProducerError(
                            f"{gate['gate_id']} packaged dependency hash mismatch"
                        )
                    copied.add(dependency_relative)
                packaged_attestation = staging.joinpath(*PurePosixPath(relative).parts)
                _validate_attestation(
                    staging,
                    packaged_attestation,
                    gate_id=gate["gate_id"],
                    candidate=value["candidate"],
                )
            from release_image_artifact import verify as verify_release_image

            image_descriptor = arguments.release_image_descriptor.resolve(strict=True)
            image = verify_release_image(
                Namespace(
                    descriptor=image_descriptor,
                    source_revision=value["candidate"]["source_revision"],
                    build_digest=value["candidate"]["build_digest"],
                    load=False,
                )
            )
            image_mode = "local" if image.get("producer_kind") == "local-automated" else "workflow"
            if provenance_modes != {image_mode}:
                raise ProducerError("release evidence and image producer modes differ")
            if image_mode == "local" and local_invocation_ids != {image.get("invocation_id")}:
                raise ProducerError("local release evidence has mixed invocation identities")
            image_directory = staging / "candidate-image"
            image_directory.mkdir(parents=True, exist_ok=True)
            packaged_descriptor = image_directory / "release-image.json"
            shutil.copyfile(image_descriptor, packaged_descriptor)
            for relative, source, digest in _local_image_provenance_files(
                image_descriptor, image
            ):
                destination = image_directory.joinpath(*PurePosixPath(relative).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                if _sha256(destination) != digest:
                    raise ProducerError("packaged local image provenance hash mismatch")
            archive = image_descriptor.parent.joinpath(
                *PurePosixPath(str(image["archive_path"])).parts
            )
            packaged_archive = image_directory.joinpath(
                *PurePosixPath(str(image["archive_path"])).parts
            )
            packaged_archive.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, packaged_archive)
            files = []
            for path in sorted(item for item in staging.rglob("*") if item.is_file()):
                relative = path.relative_to(staging).as_posix()
                files.append(
                    {"path": relative, "sha256": _sha256(path), "size_bytes": path.stat().st_size}
                )
            bundle = {
                "schema_version": 1,
                "kind": "release-evidence-bundle",
                "candidate": value["candidate"],
                "files": files,
            }
            (staging / "evidence-bundle.json").write_text(
                json.dumps(bundle, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            _verify_package_directory(staging)
        os.replace(staging, output)
        directory_descriptor = os.open(output.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {
        "evidence_files": len(copied) + 2,
        "gate_count": len(REQUIRED_GATE_IDS),
        "manifest": str(output / "release-status.json"),
        "output": str(output),
        "status": "packaged",
    }


def _verify_package_directory(root: Path) -> dict[str, Any]:
    root = root.resolve(strict=True)
    bundle_path = root / "evidence-bundle.json"
    try:
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProducerError("release evidence bundle manifest is missing or invalid") from exc
    if not isinstance(bundle, dict) or set(bundle) != {"schema_version", "kind", "candidate", "files"}:
        raise ProducerError("release evidence bundle has missing or unknown fields")
    if bundle.get("schema_version") != 1 or bundle.get("kind") != "release-evidence-bundle":
        raise ProducerError("release evidence bundle identity is invalid")
    declarations = bundle.get("files")
    if not isinstance(declarations, list) or not declarations:
        raise ProducerError("release evidence bundle has no file declarations")
    declared: dict[str, tuple[str, int]] = {}
    for item in declarations:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes"}:
            raise ProducerError("release evidence bundle file declaration is invalid")
        relative = item.get("path")
        digest = item.get("sha256")
        size = item.get("size_bytes")
        if (
            not isinstance(relative, str)
            or relative in declared
            or relative == "evidence-bundle.json"
            or HASH_PATTERN.fullmatch(str(digest)) is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise ProducerError("release evidence bundle file identity is invalid")
        path = PurePosixPath(relative)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise ProducerError("release evidence bundle file path is invalid")
        declared[relative] = (str(digest), size)
    actual: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ProducerError("release evidence bundle must not contain symbolic links")
        if path.is_file() and path != bundle_path:
            actual[path.relative_to(root).as_posix()] = path
    if set(actual) != set(declared):
        raise ProducerError("release evidence bundle contains missing or undeclared files")
    for relative, path in actual.items():
        digest, size = declared[relative]
        if path.stat().st_size != size or _sha256(path) != digest:
            raise ProducerError(f"release evidence bundle file changed: {relative}")
    manifest = root / "release-status.json"
    value = _read_manifest(manifest)
    if value.get("candidate") != bundle.get("candidate"):
        raise ProducerError("release evidence bundle candidate differs from the manifest")
    result, exit_code = aggregate(manifest)
    if exit_code != 0 or result.get("status") != "passed":
        raise ProducerError("packaged release manifest no longer passes")
    provenance_modes: set[str] = set()
    local_invocation_ids: set[str] = set()
    for gate in value["gates"]:
        _relative, attestation_path = _relative_file(root, gate["evidence_path"])
        attestation, _subject, _subject_path, provenance_mode, _files = _validate_attestation(
            root, attestation_path, gate_id=gate["gate_id"], candidate=value["candidate"]
        )
        provenance_modes.add(provenance_mode)
        if provenance_mode == "local":
            local_invocation_ids.add(attestation["source"]["invocation_id"])
    from release_image_artifact import verify as verify_release_image

    image = verify_release_image(
        Namespace(
            descriptor=root / "candidate-image" / "release-image.json",
            source_revision=value["candidate"]["source_revision"],
            build_digest=value["candidate"]["build_digest"],
            load=False,
        )
    )
    image_mode = "local" if image.get("producer_kind") == "local-automated" else "workflow"
    if provenance_modes != {image_mode}:
        raise ProducerError("release evidence and image producer modes differ")
    if image_mode == "local" and local_invocation_ids != {image.get("invocation_id")}:
        raise ProducerError("local release evidence has mixed invocation identities")
    return {"status": "verified", "files": len(actual), "candidate": value["candidate"]}


def verify_package(arguments: argparse.Namespace) -> dict[str, Any]:
    return _verify_package_directory(arguments.package)


def _add_provenance(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--build-digest", required=True)
    parser.add_argument("--fixture-hash", required=True)
    parser.add_argument("--tool-config-hash", required=True)
    parser.add_argument("--model-config-hash", required=True, help="SHA-256 or 'none'")


def main() -> int:
    parser = argparse.ArgumentParser(description="Record and package trusted release evidence")
    subparsers = parser.add_subparsers(dest="command", required=True)
    update_parser = subparsers.add_parser("update", help="mark one gate passed with verified evidence")
    update_parser.add_argument("manifest", type=Path)
    update_parser.add_argument("--gate", required=True, choices=sorted(REQUIRED_GATE_IDS))
    _add_provenance(update_parser)
    update_parser.add_argument("--environment", required=True)
    update_parser.add_argument("--tool-version", action="append", default=[])
    update_parser.add_argument("--evidence", required=True)
    update_parser.add_argument("--evidence-sha256", required=True)
    update_parser.add_argument("--executed-at", required=True)
    update_parser.add_argument("--valid-until", required=True)
    update_parser.set_defaults(handler=update)
    package_parser = subparsers.add_parser("package", help="package a complete manifest and evidence")
    package_parser.add_argument("manifest", type=Path)
    package_parser.add_argument("output", type=Path)
    package_parser.add_argument("--release-image-descriptor", type=Path, required=True)
    package_parser.set_defaults(handler=package)
    verify_parser = subparsers.add_parser(
        "verify-package", help="verify every file in a packaged release evidence bundle"
    )
    verify_parser.add_argument("package", type=Path)
    verify_parser.set_defaults(handler=verify_package)
    arguments = parser.parse_args()
    try:
        result = arguments.handler(arguments)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
