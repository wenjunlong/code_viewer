from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from performance_evidence import (
    load_bound_performance_evidence,
    validate_embedded_performance_evidence,
)

SCENARIOS = (
    "initial-deterministic",
    "initial-model",
    "small-update",
    "constraint-update",
    "page-read",
    "evidence-read",
    "publication",
    "worker-takeover",
    "background-availability",
    "retained-capacity",
)
RUN_FIELDS: dict[str, tuple[str, ...]] = {
    "initial-deterministic": (
        "duration_seconds",
        "cpu_peak_percent",
        "memory_peak_bytes",
        "errors",
    ),
    "initial-model": (
        "duration_seconds",
        "within_budget",
        "provider_latency_seconds",
        "errors",
    ),
    "small-update": ("changed_files", "duration_seconds", "semantic_match", "errors"),
    "constraint-update": (
        "changed_constraints",
        "duration_seconds",
        "semantic_match",
        "errors",
    ),
    "page-read": ("concurrency", "p95_ms", "p99_ms", "error_rate"),
    "evidence-read": ("p95_ms", "response_bytes_max", "error_rate"),
    "publication": ("p95_ms", "max_ms", "rollback_count"),
    "worker-takeover": ("recovery_seconds", "duplicate_publications"),
    "background-availability": ("requests", "error_rate", "version_mixes"),
    "retained-capacity": (
        "publications",
        "database_bytes",
        "artifact_bytes",
        "joern_cache_excluded",
    ),
}
NUMERIC_FIELDS = {
    field
    for fields in RUN_FIELDS.values()
    for field in fields
    if field not in {"within_budget", "semantic_match", "joern_cache_excluded"}
}
BOOLEAN_FIELDS = {"within_budget", "semantic_match", "joern_cache_excluded"}
EVIDENCE_FIELDS = {"raw_evidence_path", "raw_evidence_sha256"}
INTEGER_FIELDS = {
    "errors",
    "changed_files",
    "changed_constraints",
    "concurrency",
    "response_bytes_max",
    "rollback_count",
    "duplicate_publications",
    "requests",
    "version_mixes",
    "publications",
    "database_bytes",
    "artifact_bytes",
    "memory_peak_bytes",
}


def _load_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError(f"{path} must contain a JSON object")
    return value


def _positive_number(value: object, name: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be numeric")
    number = float(value)
    if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
        raise ValueError(f"{name} is outside its allowed range")
    return number


def _validate_metadata(metadata: dict[str, Any]) -> None:
    source_revision = metadata.get("source_revision")
    build_digest = metadata.get("build_digest")
    if not isinstance(source_revision, str) or re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision
    ) is None:
        raise ValueError("metadata source_revision must be a full Git or source-tree hash")
    if not isinstance(build_digest, str) or re.fullmatch(r"[0-9a-f]{64}", build_digest) is None:
        raise ValueError("metadata build_digest must be a SHA-256 digest")
    target = metadata.get("target")
    benchmark = metadata.get("benchmark")
    if not isinstance(target, dict) or not isinstance(benchmark, dict):
        raise TypeError("metadata requires target and benchmark objects")
    if _positive_number(target.get("cpu_count"), "target.cpu_count") < 8:
        raise ValueError("target requires at least 8 vCPU")
    if _positive_number(target.get("memory_gib"), "target.memory_gib") < 16:
        raise ValueError("target requires at least 16 GiB RAM")
    if "ssd" not in str(target.get("disk_type", "")).casefold():
        raise ValueError("target disk_type must identify an SSD")
    if not target.get("topology"):
        raise ValueError("target.topology is required")
    minima = {
        "java_lines": 100_000,
        "code_symbols": 30_000,
        "tool_relations": 150_000,
        "tables": 300,
        "columns": 5_000,
        "constraints_indexes": 1_500,
        "major_flows": 20,
        "core_objects": 50,
    }
    for field, minimum in minima.items():
        if _positive_number(benchmark.get(field), f"benchmark.{field}") < minimum:
            raise ValueError(f"benchmark.{field} must be at least {minimum}")
    source_files = _positive_number(benchmark.get("source_files"), "benchmark.source_files")
    if source_files == 0 or source_files > 3_000:
        raise ValueError("benchmark.source_files must be between 1 and 3000")


def _validate_run(scenario: str, value: dict[str, Any]) -> dict[str, Any]:
    required = set(RUN_FIELDS[scenario]) | EVIDENCE_FIELDS
    actual = set(value)
    if actual != required:
        missing = sorted(required - actual)
        extra = sorted(actual - required)
        raise ValueError(f"runner fields differ; missing={missing}, extra={extra}")
    normalized: dict[str, Any] = {}
    for field in EVIDENCE_FIELDS:
        item = value[field]
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field} must be a non-empty string")
        if field == "raw_evidence_sha256" and re.fullmatch(r"[0-9a-f]{64}", item) is None:
            raise ValueError("raw_evidence_sha256 must be a lowercase SHA-256")
        normalized[field] = item
    for field in RUN_FIELDS[scenario]:
        item = value[field]
        if field in BOOLEAN_FIELDS:
            if not isinstance(item, bool):
                raise ValueError(f"{field} must be boolean")
            normalized[field] = item
        elif field in NUMERIC_FIELDS:
            number = _positive_number(item, field)
            if field in INTEGER_FIELDS:
                if not number.is_integer():
                    raise ValueError(f"{field} must be an integer")
                normalized[field] = int(number)
            else:
                normalized[field] = number
    return normalized


def _bind_raw_evidence(
    run: dict[str, Any],
    *,
    metadata: dict[str, Any],
    metadata_path: Path,
    report_dir: Path,
    scenario: str,
    index: int,
    environment_evidence: dict[str, Any],
    environment_hash: str,
    workload_manifest: dict[str, Any],
    workload_hash: str,
) -> None:
    declared = Path(run["raw_evidence_path"])
    source = declared if declared.is_absolute() else metadata_path.parent / declared
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"raw evidence for {scenario} run {index} is missing or symbolic")
    payload = source.read_bytes()
    if len(payload) > 50 * 1024 * 1024:
        raise ValueError(f"raw evidence for {scenario} run {index} exceeds 50 MiB")
    actual_hash = hashlib.sha256(payload).hexdigest()
    if actual_hash != run["raw_evidence_sha256"]:
        raise ValueError(f"raw evidence SHA-256 differs for {scenario} run {index}")
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValueError(f"raw evidence for {scenario} run {index} is not JSON") from exc
    if not isinstance(decoded, dict):
        raise TypeError(f"raw evidence for {scenario} run {index} must be a JSON object")
    expected_binding = {
        "scenario": scenario,
        "run_index": index,
        "source_revision": metadata["source_revision"],
        "build_digest": metadata["build_digest"],
    }
    if scenario == "initial-model":
        model_config_hash = metadata.get("model_config_hash")
        if not isinstance(model_config_hash, str) or re.fullmatch(
            r"[0-9a-f]{64}", model_config_hash
        ) is None:
            raise ValueError("initial-model metadata requires model_config_hash")
        expected_binding["model_config_hash"] = model_config_hash
    if any(decoded.get(field) != value for field, value in expected_binding.items()):
        raise ValueError(f"raw evidence candidate binding differs for {scenario} run {index}")
    validate_embedded_performance_evidence(
        decoded,
        environment=environment_evidence,
        environment_hash=environment_hash,
        workload=workload_manifest,
        workload_hash=workload_hash,
    )
    normalized_result = decoded.get("normalized_result")
    measured_result = {field: run[field] for field in RUN_FIELDS[scenario]}
    if normalized_result != measured_result:
        raise ValueError(
            f"raw evidence normalized result differs for {scenario} run {index}"
        )
    target_dir = report_dir / "raw"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{scenario}-{index}.json"
    if source.resolve() != target.resolve():
        target.write_bytes(payload)
    run["raw_evidence_path"] = target.relative_to(report_dir).as_posix()


def _run_passed(scenario: str, run: dict[str, Any]) -> bool:
    if scenario == "initial-deterministic":
        return run["duration_seconds"] <= 1800 and run["errors"] == 0
    if scenario == "initial-model":
        return run["duration_seconds"] <= 900 and run["within_budget"] and run["errors"] == 0
    if scenario == "small-update":
        return (
            run["changed_files"] <= 10
            and run["duration_seconds"] <= 300
            and run["semantic_match"]
            and run["errors"] == 0
        )
    if scenario == "constraint-update":
        return (
            run["changed_constraints"] == 1
            and run["duration_seconds"] <= 180
            and run["semantic_match"]
            and run["errors"] == 0
        )
    if scenario == "page-read":
        return (
            run["concurrency"] >= 10
            and run["p95_ms"] < 400
            and run["p99_ms"] < 1000
            and run["error_rate"] < 0.001
        )
    if scenario == "evidence-read":
        return (
            run["p95_ms"] < 500
            and run["response_bytes_max"] <= 200_000
            and run["error_rate"] == 0
        )
    if scenario == "publication":
        return (
            run["p95_ms"] < 3000
            and run["max_ms"] <= 10_000
            and run["rollback_count"] == 0
        )
    if scenario == "worker-takeover":
        return run["recovery_seconds"] <= 90 and run["duplicate_publications"] == 0
    if scenario == "background-availability":
        return run["requests"] > 0 and run["error_rate"] < 0.001 and run["version_mixes"] == 0
    return (
        run["publications"] >= 20
        and run["database_bytes"] + run["artifact_bytes"] <= 10 * 1024**3
        and run["joern_cache_excluded"]
    )


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)]


def _summarize(runs: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for field in runs[0]:
        if field in EVIDENCE_FIELDS:
            continue
        values = [run[field] for run in runs]
        if field in BOOLEAN_FIELDS:
            summary[field] = {"all": all(values)}
        else:
            numbers = [float(value) for value in values]
            summary[field] = {
                "median": round(_percentile(numbers, 0.5), 6),
                "p95": round(_percentile(numbers, 0.95), 6),
                "max": round(max(numbers), 6),
            }
    return summary


def _execute_scenario(
    scenario: str,
    *,
    runner: Path,
    metadata_path: Path,
    metadata: dict[str, Any],
    runs: int,
    timeout_seconds: float,
    report_dir: Path,
    environment_evidence: dict[str, Any],
    environment_hash: str,
    workload_manifest: dict[str, Any],
    workload_hash: str,
) -> dict[str, Any]:
    raw_runs: list[dict[str, Any]] = []
    for index in range(1, runs + 1):
        completed = subprocess.run(
            [
                str(runner),
                "--scenario",
                scenario,
                "--run-index",
                str(index),
                "--metadata-file",
                str(metadata_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"runner failed for {scenario} run {index} with exit {completed.returncode}: "
                f"{completed.stderr[-1000:]}"
            )
        try:
            decoded = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(f"runner output for {scenario} run {index} is not JSON") from exc
        if not isinstance(decoded, dict):
            raise TypeError(f"runner output for {scenario} run {index} must be an object")
        run = _validate_run(scenario, decoded)
        _bind_raw_evidence(
            run,
            metadata=metadata,
            metadata_path=metadata_path,
            report_dir=report_dir,
            scenario=scenario,
            index=index,
            environment_evidence=environment_evidence,
            environment_hash=environment_hash,
            workload_manifest=workload_manifest,
            workload_hash=workload_hash,
        )
        raw_runs.append(run)

    canonical = json.dumps(raw_runs, sort_keys=True, separators=(",", ":")).encode()
    report = {
        "schema_version": 1,
        "scenario": scenario,
        "status": "passed" if all(_run_passed(scenario, run) for run in raw_runs) else "failed",
        "executed_at": datetime.now(UTC).isoformat(),
        "source_revision": metadata["source_revision"],
        "build_digest": metadata["build_digest"],
        "target": metadata["target"],
        "benchmark": metadata["benchmark"],
        "environment_evidence_sha256": environment_hash,
        "workload_manifest_sha256": workload_hash,
        "runner": runner.name,
        "run_count": len(raw_runs),
        "raw_runs_sha256": hashlib.sha256(canonical).hexdigest(),
        "raw_runs": raw_runs,
        "summary": _summarize(raw_runs),
    }
    if scenario == "initial-model":
        report["model_config_hash"] = metadata["model_config_hash"]
    (report_dir / f"{scenario}.json").write_text(
        json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return report


def _write_not_run(report_dir: Path, scenarios: tuple[str, ...], reason: str) -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    for scenario in scenarios:
        report = {
            "schema_version": 1,
            "scenario": scenario,
            "status": "not-run",
            "reason": reason,
            "executed_at": datetime.now(UTC).isoformat(),
        }
        (report_dir / f"{scenario}.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the ten production performance gates")
    parser.add_argument("--scenario", choices=(*SCENARIOS, "all"), required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--runner", type=Path)
    parser.add_argument("--metadata-file", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--timeout-seconds", type=float, default=3600)
    args = parser.parse_args()
    scenarios = SCENARIOS if args.scenario == "all" else (args.scenario,)
    runner = args.runner or (
        Path(value) if (value := os.environ.get("A_SYSTEM_PERFORMANCE_RUNNER")) else None
    )
    metadata_path = args.metadata_file or (
        Path(value) if (value := os.environ.get("A_SYSTEM_PERFORMANCE_METADATA_FILE")) else None
    )
    if runner is None or metadata_path is None or not runner.is_file() or not metadata_path.is_file():
        _write_not_run(args.report_dir, scenarios, "runner or metadata file is unavailable")
        print("not-run: performance runner and metadata file are required", file=sys.stderr)
        return 3
    if args.runs < 5 or args.timeout_seconds <= 0:
        print("invalid configuration: at least five runs and a positive timeout are required", file=sys.stderr)
        return 2
    try:
        metadata = _load_object(metadata_path)
        _validate_metadata(metadata)
        environment_evidence, environment_hash, workload_manifest, workload_hash = (
            load_bound_performance_evidence(metadata, verify_workload_payload=True)
        )
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"invalid performance metadata: {exc}", file=sys.stderr)
        return 2
    args.report_dir.mkdir(parents=True, exist_ok=True)
    reports: list[dict[str, Any]] = []
    try:
        for scenario in scenarios:
            reports.append(
                _execute_scenario(
                    scenario,
                    runner=runner.resolve(),
                    metadata_path=metadata_path.resolve(),
                    metadata=metadata,
                    runs=args.runs,
                    timeout_seconds=args.timeout_seconds,
                    report_dir=args.report_dir,
                    environment_evidence=environment_evidence,
                    environment_hash=environment_hash,
                    workload_manifest=workload_manifest,
                    workload_hash=workload_hash,
                )
            )
    except (OSError, subprocess.TimeoutExpired, RuntimeError, TypeError, ValueError) as exc:
        print(f"performance acceptance failed to execute: {exc}", file=sys.stderr)
        return 1
    aggregate = {
        "schema_version": 1,
        "status": "passed" if all(report["status"] == "passed" for report in reports) else "failed",
        "scenario_count": len(reports),
        "passed": sum(report["status"] == "passed" for report in reports),
        "failed": sum(report["status"] == "failed" for report in reports),
        "source_revision": metadata["source_revision"],
        "build_digest": metadata["build_digest"],
        "environment_evidence_sha256": environment_hash,
        "workload_manifest_sha256": workload_hash,
    }
    (args.report_dir / "summary.json").write_text(
        json.dumps(aggregate, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(aggregate, ensure_ascii=True, sort_keys=True))
    return 0 if aggregate["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
