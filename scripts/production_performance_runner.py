#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from performance_evidence import load_bound_performance_evidence

SCENARIOS = {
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
}
OBSERVATION_FIELDS = {
    "initial-deterministic": {"cpu_peak_percent", "memory_peak_bytes", "errors"},
    "initial-model": {"within_budget", "provider_latency_seconds", "errors"},
    "small-update": {"changed_files", "duration_seconds", "semantic_match", "errors"},
    "constraint-update": {
        "changed_constraints",
        "duration_seconds",
        "semantic_match",
        "errors",
    },
    "page-read": {"concurrency", "latencies_ms", "statuses"},
    "evidence-read": {"latencies_ms", "statuses", "response_bytes"},
    "publication": {"latencies_ms", "rollback_count"},
    "worker-takeover": {"recovery_seconds", "duplicate_publications"},
    "background-availability": {
        "statuses",
        "publication_sequences",
        "response_version_mixes",
    },
    "retained-capacity": {
        "publications",
        "database_bytes",
        "artifact_bytes",
        "joern_cache_excluded",
    },
}


class NotRunError(RuntimeError):
    pass


def _object(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotRunError(f"{description} is unavailable or invalid") from exc
    if not isinstance(value, dict):
        raise NotRunError(f"{description} must contain a JSON object")
    return value


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"probe field {name} must be numeric")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"probe field {name} is outside its allowed range")
    return result


def _integer(value: object, name: str) -> int:
    result = _number(value, name)
    if not result.is_integer():
        raise ValueError(f"probe field {name} must be an integer")
    return int(result)


def _boolean(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"probe field {name} must be boolean")
    return value


def _numbers(value: object, name: str) -> list[float]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"probe field {name} must be a non-empty array")
    return [_number(item, f"{name}[]") for item in value]


def _integers(value: object, name: str) -> list[int]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"probe field {name} must be a non-empty array")
    return [_integer(item, f"{name}[]") for item in value]


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)]


def _error_rate(statuses: list[int]) -> float:
    failures = sum(status < 200 or status >= 400 for status in statuses)
    return failures / len(statuses)


def _result(
    scenario: str, observation: dict[str, Any], elapsed: float
) -> dict[str, Any]:
    expected = OBSERVATION_FIELDS[scenario]
    actual = set(observation)
    if actual != expected:
        raise ValueError(
            f"probe fields differ; missing={sorted(expected - actual)}, "
            f"extra={sorted(actual - expected)}"
        )
    duration = round(elapsed, 6)
    if scenario == "initial-deterministic":
        return {
            "duration_seconds": duration,
            "cpu_peak_percent": _number(
                observation.get("cpu_peak_percent"), "cpu_peak_percent"
            ),
            "memory_peak_bytes": _integer(
                observation.get("memory_peak_bytes"), "memory_peak_bytes"
            ),
            "errors": _integer(observation.get("errors"), "errors"),
        }
    if scenario == "initial-model":
        return {
            "duration_seconds": duration,
            "within_budget": _boolean(
                observation.get("within_budget"), "within_budget"
            ),
            "provider_latency_seconds": _number(
                observation.get("provider_latency_seconds"), "provider_latency_seconds"
            ),
            "errors": _integer(observation.get("errors"), "errors"),
        }
    if scenario == "small-update":
        return {
            "changed_files": _integer(
                observation.get("changed_files"), "changed_files"
            ),
            "duration_seconds": round(
                _number(observation.get("duration_seconds"), "duration_seconds"), 6
            ),
            "semantic_match": _boolean(
                observation.get("semantic_match"), "semantic_match"
            ),
            "errors": _integer(observation.get("errors"), "errors"),
        }
    if scenario == "constraint-update":
        return {
            "changed_constraints": _integer(
                observation.get("changed_constraints"), "changed_constraints"
            ),
            "duration_seconds": round(
                _number(observation.get("duration_seconds"), "duration_seconds"), 6
            ),
            "semantic_match": _boolean(
                observation.get("semantic_match"), "semantic_match"
            ),
            "errors": _integer(observation.get("errors"), "errors"),
        }
    if scenario == "page-read":
        latencies = _numbers(observation.get("latencies_ms"), "latencies_ms")
        statuses = _integers(observation.get("statuses"), "statuses")
        if len(latencies) != len(statuses):
            raise ValueError("page-read latency and status sample counts differ")
        return {
            "concurrency": _integer(observation.get("concurrency"), "concurrency"),
            "p95_ms": round(_percentile(latencies, 0.95), 6),
            "p99_ms": round(_percentile(latencies, 0.99), 6),
            "error_rate": round(_error_rate(statuses), 8),
        }
    if scenario == "evidence-read":
        latencies = _numbers(observation.get("latencies_ms"), "latencies_ms")
        statuses = _integers(observation.get("statuses"), "statuses")
        sizes = _integers(observation.get("response_bytes"), "response_bytes")
        if len({len(latencies), len(statuses), len(sizes)}) != 1:
            raise ValueError("evidence-read sample counts differ")
        return {
            "p95_ms": round(_percentile(latencies, 0.95), 6),
            "response_bytes_max": max(sizes),
            "error_rate": round(_error_rate(statuses), 8),
        }
    if scenario == "publication":
        latencies = _numbers(observation.get("latencies_ms"), "latencies_ms")
        return {
            "p95_ms": round(_percentile(latencies, 0.95), 6),
            "max_ms": round(max(latencies), 6),
            "rollback_count": _integer(
                observation.get("rollback_count"), "rollback_count"
            ),
        }
    if scenario == "worker-takeover":
        return {
            "recovery_seconds": round(
                _number(observation.get("recovery_seconds"), "recovery_seconds"), 6
            ),
            "duplicate_publications": _integer(
                observation.get("duplicate_publications"), "duplicate_publications"
            ),
        }
    if scenario == "background-availability":
        statuses = _integers(observation.get("statuses"), "statuses")
        sequences = _integers(
            observation.get("publication_sequences"), "publication_sequences"
        )
        if len(statuses) != len(sequences):
            raise ValueError("background-availability sample counts differ")
        version_mixes = sum(
            1 for item in observation.get("response_version_mixes", []) if bool(item)
        )
        mixes = observation.get("response_version_mixes")
        if (
            not isinstance(mixes, list)
            or len(mixes) != len(statuses)
            or not all(isinstance(item, bool) for item in mixes)
        ):
            raise ValueError(
                "response_version_mixes must contain one boolean per request"
            )
        return {
            "requests": len(statuses),
            "error_rate": round(_error_rate(statuses), 8),
            "version_mixes": version_mixes,
        }
    return {
        "publications": _integer(observation.get("publications"), "publications"),
        "database_bytes": _integer(observation.get("database_bytes"), "database_bytes"),
        "artifact_bytes": _integer(observation.get("artifact_bytes"), "artifact_bytes"),
        "joern_cache_excluded": _boolean(
            observation.get("joern_cache_excluded"), "joern_cache_excluded"
        ),
    }


def _configuration(metadata: dict[str, Any]) -> tuple[dict[str, Any], Path]:
    value = os.environ.get("A_SYSTEM_PERFORMANCE_CONFIG_FILE", "").strip()
    if not value:
        raise NotRunError("A_SYSTEM_PERFORMANCE_CONFIG_FILE is required")
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise NotRunError("performance config must be an existing absolute file")
    config = _object(path, "performance config")
    if config.get("schema_version") != 1:
        raise NotRunError("performance config schema_version must be 1")
    for field in ("source_revision", "build_digest"):
        if config.get(field) != metadata.get(field):
            raise NotRunError(
                f"performance config {field} does not match candidate metadata"
            )
    evidence_value = config.get("evidence_dir")
    if not isinstance(evidence_value, str) or not Path(evidence_value).is_absolute():
        raise NotRunError("performance config evidence_dir must be absolute")
    evidence_dir = Path(evidence_value)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    return config, evidence_dir


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect real production G11 performance observations"
    )
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), required=True)
    parser.add_argument("--run-index", type=int, required=True)
    parser.add_argument("--metadata-file", type=Path, required=True)
    args = parser.parse_args()
    if args.run_index < 1:
        print("invalid run index", file=sys.stderr)
        return 2
    try:
        metadata = _object(args.metadata_file, "performance metadata")
        environment_evidence, environment_hash, workload_manifest, workload_hash = (
            load_bound_performance_evidence(metadata)
        )
        config, evidence_dir = _configuration(metadata)
        model_config_hash = metadata.get("model_config_hash")
        if args.scenario == "initial-model" and (
            not isinstance(model_config_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", model_config_hash) is None
            or config.get("model_config_hash") != model_config_hash
        ):
            raise NotRunError(
                "initial-model metadata and runner config require the same model_config_hash"
            )
        scenarios = config.get("scenarios")
        if not isinstance(scenarios, dict) or not isinstance(
            scenarios.get(args.scenario), dict
        ):
            raise NotRunError(f"production probe for {args.scenario} is not configured")
        probe = scenarios[args.scenario]
        command = probe.get("command")
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) and item for item in command)
        ):
            raise NotRunError(
                f"production probe command for {args.scenario} is unavailable"
            )
        timeout = _number(probe.get("timeout_seconds", 3600), "timeout_seconds")
        if timeout <= 0:
            raise ValueError("timeout_seconds must be positive")
        environment = os.environ.copy()
        environment.update(
            {
                "A_SYSTEM_PERFORMANCE_SCENARIO": args.scenario,
                "A_SYSTEM_PERFORMANCE_RUN_INDEX": str(args.run_index),
                "A_SYSTEM_PERFORMANCE_METADATA_FILE": str(args.metadata_file.resolve()),
            }
        )
        started = time.monotonic()
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=environment,
        )
        elapsed = time.monotonic() - started
        if completed.returncode != 0:
            print(
                f"production probe failed for {args.scenario} with exit {completed.returncode}: "
                f"{completed.stderr[-1000:]}",
                file=sys.stderr,
            )
            return 1
        try:
            observation = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError("production probe stdout must be one JSON object") from exc
        if not isinstance(observation, dict):
            raise TypeError("production probe stdout must be one JSON object")
        result = _result(args.scenario, observation, elapsed)
        evidence = {
            "schema_version": 1,
            "scenario": args.scenario,
            "run_index": args.run_index,
            "source_revision": metadata.get("source_revision"),
            "build_digest": metadata.get("build_digest"),
            "command_sha256": _digest(command),
            "elapsed_seconds": round(elapsed, 6),
            "environment_evidence": environment_evidence,
            "environment_evidence_sha256": environment_hash,
            "observation": observation,
            "normalized_result": result,
            "workload_manifest": workload_manifest,
            "workload_manifest_sha256": workload_hash,
        }
        if args.scenario == "initial-model":
            evidence["model_config_hash"] = model_config_hash
        evidence_path = evidence_dir / f"{args.scenario}-{args.run_index}.json"
        evidence_payload = (
            json.dumps(evidence, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        evidence_path.write_bytes(evidence_payload)
        result["raw_evidence_path"] = str(evidence_path.resolve())
        result["raw_evidence_sha256"] = hashlib.sha256(evidence_payload).hexdigest()
        print(json.dumps(result, sort_keys=True))
        return 0
    except NotRunError as exc:
        print(f"not-run: {exc}", file=sys.stderr)
        return 3
    except (OSError, subprocess.TimeoutExpired, TypeError, ValueError) as exc:
        print(f"production performance probe failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
