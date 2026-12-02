from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import sys
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from release_manifest_producer import package, update, verify_package
from release_status_init import GATES

REPOSITORY_ARTIFACTS = {
    "G01": "repository-gate-evidence",
    "G02": "playwright-evidence",
    "G03": "postgres-matrix-evidence",
    "G04": "repository-gate-evidence",
    "G05": "compose-evidence",
    "G06": "backup-restore-evidence",
    "G07": "supply-chain-evidence",
    "G08": "repository-gate-evidence",
}
PERFORMANCE_SCENARIOS = {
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


class AssembleError(ValueError):
    pass


def _object(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique(root: Path, predicate: Any, description: str) -> Path:
    matches = [path for path in root.rglob("*.json") if predicate(_object(path))]
    if len(matches) != 1:
        raise AssembleError(f"{description} must have exactly one report, found {len(matches)}")
    return matches[0]


def _repository_subject(root: Path, gate_id: str) -> Path:
    artifact = root / REPOSITORY_ARTIFACTS[gate_id]
    return _unique(
        artifact,
        lambda value: value is not None
        and value.get("kind") == "repository-gate-decision"
        and value.get("gate_id") == gate_id,
        f"{gate_id} repository evidence",
    )


def _model_subject(root: Path, model_config_hash: str) -> Path:
    return _unique(
        root / "model-rubric-evidence",
        lambda value: value is not None
        and value.get("automated_pass") is True
        and value.get("configuration_sha256") == model_config_hash,
        "G09 model evidence",
    )


def _performance_subject(root: Path, scenario: str, model_config_hash: str) -> Path:
    subject = _unique(
        root / "performance-evidence",
        lambda value: value is not None
        and value.get("scenario") == scenario
        and value.get("status") == "passed",
        f"{scenario} performance evidence",
    )
    if scenario == "initial-model" and _object(subject).get("model_config_hash") != model_config_hash:
        raise AssembleError("G11b performance evidence differs from the frozen model configuration")
    return subject


def _dependencies(subject: Path, gate_id: str) -> list[tuple[PurePosixPath, str]]:
    report = _object(subject)
    if report is None:
        raise AssembleError(f"{gate_id} subject is not a JSON object")
    if gate_id in REPOSITORY_ARTIFACTS:
        declarations = report.get("evidence")
    elif gate_id in PERFORMANCE_SCENARIOS:
        runs = report.get("raw_runs")
        if not isinstance(runs, list):
            raise AssembleError(f"{gate_id} performance subject has no raw runs")
        declarations = [
            {"path": run.get("raw_evidence_path"), "sha256": run.get("raw_evidence_sha256")}
            for run in runs
            if isinstance(run, dict)
        ]
    else:
        return []
    if not isinstance(declarations, list) or not declarations:
        raise AssembleError(f"{gate_id} subject has no evidence dependencies")
    result: list[tuple[PurePosixPath, str]] = []
    for declaration in declarations:
        if not isinstance(declaration, dict) or set(declaration) not in (
            {"path", "sha256"},
            {"id", "path", "sha256"},
        ):
            raise AssembleError(f"{gate_id} has an invalid dependency declaration")
        relative = PurePosixPath(str(declaration.get("path", "")))
        digest = declaration.get("sha256")
        if (
            relative.is_absolute()
            or not relative.parts
            or any(part in {"", ".", ".."} for part in relative.parts)
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            raise AssembleError(f"{gate_id} dependency identity is invalid")
        result.append((relative, digest))
    return result


def _copy_subject(workspace: Path, gate_id: str, source: Path) -> Path:
    destination_root = workspace / "evidence" / gate_id / "subject"
    destination_root.mkdir(parents=True, exist_ok=False)
    destination = destination_root / "report.json"
    shutil.copyfile(source, destination)
    for relative, expected_hash in _dependencies(source, gate_id):
        source_dependency = source.parent.joinpath(*relative.parts)
        current = source.parent
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise AssembleError(f"{gate_id} dependency path contains a symbolic link: {relative}")
        try:
            source_dependency.resolve(strict=True).relative_to(source.parent.resolve(strict=True))
        except (OSError, ValueError) as exc:
            raise AssembleError(f"{gate_id} dependency escapes its evidence directory: {relative}") from exc
        if (
            not source_dependency.is_file()
            or _sha256(source_dependency) != expected_hash
        ):
            raise AssembleError(f"{gate_id} dependency is missing or changed: {relative}")
        dependency_destination = destination_root.joinpath(*relative.parts)
        dependency_destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_dependency, dependency_destination)
    return destination


def _executed_at(subject: Path, gate_id: str) -> str:
    report = _object(subject)
    if report is None:
        raise AssembleError(f"{gate_id} subject is invalid")
    field = "finished_at" if gate_id == "G09" else "executed_at"
    value = report.get(field)
    if not isinstance(value, str):
        raise AssembleError(f"{gate_id} subject has no {field}")
    try:
        timestamp = datetime.fromisoformat(value).astimezone(UTC)
    except ValueError as exc:
        raise AssembleError(f"{gate_id} execution timestamp is invalid") from exc
    if timestamp > datetime.now(UTC):
        raise AssembleError(f"{gate_id} execution timestamp is in the future")
    return timestamp.isoformat()


def _attest_and_update(
    *,
    workspace: Path,
    manifest: Path,
    candidate: dict[str, Any],
    gate_id: str,
    source: Path,
    source_workflow: str,
    source_run_id: int | None,
    source_artifact: str,
    producer_run_id: int | None,
    invocation_id: str | None,
    run_manifest: str | None,
    run_manifest_sha256: str | None,
    environment: str,
    local_tool_versions: dict[str, str] | None,
) -> None:
    subject = _copy_subject(workspace, gate_id, source)
    executed_at = _executed_at(subject, gate_id)
    tool_versions = local_tool_versions or {
        "evidence-assembler": "1",
        "python": platform.python_version(),
    }
    if invocation_id is None:
        attestation_source: dict[str, Any] = {
            "producer_workflow": ".github/workflows/release-evidence.yml",
            "producer_run_id": producer_run_id,
            "evidence_workflow": source_workflow,
            "evidence_run_id": source_run_id,
            "evidence_artifact": source_artifact,
        }
    else:
        attestation_source = {
            "kind": "local-automated",
            "invocation_id": invocation_id,
            "run_manifest": run_manifest,
            "run_manifest_sha256": run_manifest_sha256,
            "evidence_artifact": source_artifact,
        }
    attestation = {
        "schema_version": 1,
        "kind": "automated-gate-attestation",
        "gate_id": gate_id,
        "status": "passed",
        "candidate": candidate,
        "command": GATES[gate_id][1],
        "environment": environment,
        "tool_versions": tool_versions,
        "executed_at": executed_at,
        "source": attestation_source,
        "subject": {
            "path": subject.relative_to(workspace).as_posix(),
            "sha256": _sha256(subject),
        },
    }
    attestation_path = workspace / "evidence" / gate_id / "attestation.json"
    attestation_path.write_text(
        json.dumps(attestation, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    update(
        Namespace(
            manifest=manifest,
            gate=gate_id,
            source_revision=candidate["source_revision"],
            build_digest=candidate["build_digest"],
            fixture_hash=candidate["fixture_hash"],
            tool_config_hash=candidate["tool_config_hash"],
            model_config_hash=candidate["model_config_hash"] or "none",
            environment=environment,
            tool_version=[f"{name}={version}" for name, version in tool_versions.items()],
            evidence=attestation_path.relative_to(workspace).as_posix(),
            evidence_sha256=_sha256(attestation_path),
            executed_at=executed_at,
            valid_until=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
        )
    )


def assemble(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve(strict=True)
    manifest = workspace / "release-status.json"
    value = _object(manifest)
    if value is None or not isinstance(value.get("candidate"), dict):
        raise AssembleError("release workspace has no valid candidate manifest")
    candidate = value["candidate"]
    if candidate.get("source_revision") != args.candidate_ref:
        raise AssembleError("release workspace differs from candidate_ref")
    run_ids = (args.repository_run_id, args.runtime_run_id, args.producer_run_id)
    if args.provenance_mode == "workflow":
        if args.invocation_id is not None or args.local_run_manifest is not None or any(
            not isinstance(value, int) or value <= 0 for value in run_ids
        ):
            raise AssembleError("workflow provenance requires positive run IDs and no invocation ID")
        invocation_id = None
        run_manifest_relative = None
        run_manifest_sha256 = None
        local_run_environment = None
        local_tool_versions = None
    else:
        if (
            len(args.candidate_ref) != 64
            or args.invocation_id is None
            or args.local_run_manifest is None
            or any(value is not None for value in run_ids)
        ):
            raise AssembleError(
                "local provenance requires a 64-character source, invocation ID, run manifest, and no run IDs"
            )
        invocation_id = args.invocation_id
        run_manifest_path = args.local_run_manifest.resolve(strict=True)
        try:
            run_manifest_relative = run_manifest_path.relative_to(workspace).as_posix()
        except ValueError as exc:
            raise AssembleError("local run manifest must be inside the release workspace") from exc
        run_manifest_sha256 = _sha256(run_manifest_path)
        local_run = _object(run_manifest_path)
        if (
            local_run is None
            or local_run.get("invocation_id") != invocation_id
            or local_run.get("candidate") != candidate
            or not isinstance(local_run.get("environment"), str)
            or not local_run["environment"].strip()
            or not isinstance(local_run.get("tool_versions"), dict)
            or not local_run["tool_versions"]
        ):
            raise AssembleError("local run manifest identity or execution metadata is invalid")
        local_run_environment = local_run["environment"]
        local_tool_versions = local_run["tool_versions"]
    model_config_hash = candidate.get("model_config_hash")
    if not isinstance(model_config_hash, str) or len(model_config_hash) != 64:
        raise AssembleError("release candidate requires a frozen model_config_hash")

    for gate_id, artifact in REPOSITORY_ARTIFACTS.items():
        _attest_and_update(
            workspace=workspace,
            manifest=manifest,
            candidate=candidate,
            gate_id=gate_id,
            source=_repository_subject(args.repository_evidence, gate_id),
            source_workflow=".github/workflows/acceptance.yml",
            source_run_id=args.repository_run_id,
            source_artifact=artifact,
            producer_run_id=args.producer_run_id,
            invocation_id=invocation_id,
            run_manifest=run_manifest_relative,
            run_manifest_sha256=run_manifest_sha256,
            local_tool_versions=local_tool_versions,
            environment=(
                "repository-acceptance ubuntu-24.04"
                if invocation_id is None
                else local_run_environment
            ),
        )
    _attest_and_update(
        workspace=workspace,
        manifest=manifest,
        candidate=candidate,
        gate_id="G09",
        source=_model_subject(args.runtime_evidence, model_config_hash),
        source_workflow=".github/workflows/runtime-evidence.yml",
        source_run_id=args.runtime_run_id,
        source_artifact="model-rubric-evidence",
        producer_run_id=args.producer_run_id,
        invocation_id=invocation_id,
        run_manifest=run_manifest_relative,
        run_manifest_sha256=run_manifest_sha256,
        local_tool_versions=local_tool_versions,
        environment=(
            "runtime-evidence self-hosted linux"
            if invocation_id is None
            else local_run_environment
        ),
    )
    for gate_id, scenario in PERFORMANCE_SCENARIOS.items():
        _attest_and_update(
            workspace=workspace,
            manifest=manifest,
            candidate=candidate,
            gate_id=gate_id,
            source=_performance_subject(args.runtime_evidence, scenario, model_config_hash),
            source_workflow=".github/workflows/runtime-evidence.yml",
            source_run_id=args.runtime_run_id,
            source_artifact="performance-evidence",
            producer_run_id=args.producer_run_id,
            invocation_id=invocation_id,
            run_manifest=run_manifest_relative,
            run_manifest_sha256=run_manifest_sha256,
            local_tool_versions=local_tool_versions,
            environment=(
                "runtime-evidence self-hosted linux"
                if invocation_id is None
                else local_run_environment
            ),
        )

    package(
        Namespace(
            manifest=manifest,
            output=args.output,
            release_image_descriptor=args.release_image_descriptor,
        )
    )
    verified = verify_package(Namespace(package=args.output))
    return {"status": "passed", "gates": len(GATES), "package": verified}


def main() -> int:
    parser = argparse.ArgumentParser(description="Assemble all automatic release evidence in one pass")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--repository-evidence", type=Path, required=True)
    parser.add_argument("--runtime-evidence", type=Path, required=True)
    parser.add_argument("--release-image-descriptor", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--candidate-ref", required=True)
    parser.add_argument("--provenance-mode", choices=("workflow", "local"), default="workflow")
    parser.add_argument("--repository-run-id", type=int)
    parser.add_argument("--runtime-run-id", type=int)
    parser.add_argument("--producer-run-id", type=int)
    parser.add_argument("--invocation-id")
    parser.add_argument("--local-run-manifest", type=Path)
    args = parser.parse_args()
    try:
        result = assemble(args)
    except (OSError, ValueError) as exc:
        print(f"release evidence assembly failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
