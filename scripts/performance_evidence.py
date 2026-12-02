from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

GIB = 1024**3
SHA256 = re.compile(r"[0-9a-f]{64}")


def _object(path: Path, description: str) -> tuple[dict[str, Any], str]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError(f"{description} must be an absolute regular file")
    payload = path.read_bytes()
    if len(payload) > 1024 * 1024:
        raise ValueError(f"{description} exceeds 1 MiB")
    try:
        value = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{description} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise TypeError(f"{description} must contain one JSON object")
    return value, hashlib.sha256(payload).hexdigest()


def _exact_keys(value: dict[str, Any], expected: set[str], description: str) -> None:
    actual = set(value)
    if actual != expected:
        raise ValueError(
            f"{description} fields differ; missing={sorted(expected - actual)}, "
            f"extra={sorted(actual - expected)}"
        )


def _integer(value: object, description: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{description} must be a non-negative integer")
    return value


def _sha(value: object, description: str) -> str:
    if not isinstance(value, str) or SHA256.fullmatch(value) is None:
        raise ValueError(f"{description} must be a lowercase SHA-256")
    return value


def load_bound_performance_evidence(
    metadata: dict[str, Any],
    *,
    verify_workload_payload: bool = False,
) -> tuple[dict[str, Any], str, dict[str, Any], str]:
    source_revision = metadata.get("source_revision")
    build_digest = metadata.get("build_digest")
    target = metadata.get("target")
    benchmark = metadata.get("benchmark")
    if not isinstance(target, dict) or not isinstance(benchmark, dict):
        raise TypeError("metadata requires target and benchmark objects")

    environment_path = Path(str(metadata.get("environment_evidence_file", "")))
    workload_path = Path(str(metadata.get("workload_manifest_file", "")))
    environment, environment_hash = _object(
        environment_path, "environment evidence"
    )
    workload, workload_hash = _object(workload_path, "workload manifest")
    if environment_hash != _sha(
        metadata.get("environment_evidence_sha256"),
        "metadata.environment_evidence_sha256",
    ):
        raise ValueError("environment evidence SHA-256 differs from metadata")
    if workload_hash != _sha(
        metadata.get("workload_manifest_sha256"),
        "metadata.workload_manifest_sha256",
    ):
        raise ValueError("workload manifest SHA-256 differs from metadata")

    _exact_keys(
        environment,
        {"schema_version", "collector", "source_revision", "build_digest", "host", "topology"},
        "environment evidence",
    )
    if environment.get("schema_version") != 1:
        raise ValueError("environment evidence schema_version must be 1")
    if environment.get("collector") != "scripts/performance_environment.py":
        raise ValueError("environment evidence is not from the approved collector")
    if environment.get("source_revision") != source_revision or environment.get(
        "build_digest"
    ) != build_digest:
        raise ValueError("environment evidence candidate binding differs")
    host = environment.get("host")
    topology = environment.get("topology")
    if not isinstance(host, dict) or not isinstance(topology, dict):
        raise TypeError("environment evidence requires host and topology objects")
    _exact_keys(
        host,
        {"cpu_count", "memory_bytes", "disk_type", "disk_model"},
        "environment host",
    )
    cpu_count = _integer(host.get("cpu_count"), "environment host.cpu_count")
    memory_bytes = _integer(host.get("memory_bytes"), "environment host.memory_bytes")
    disk_type = host.get("disk_type")
    disk_model = host.get("disk_model")
    if cpu_count < 8 or memory_bytes < 16 * GIB:
        raise ValueError("environment host is below 8 CPU or 16 GiB")
    if not isinstance(disk_type, str) or "ssd" not in disk_type.casefold():
        raise ValueError("environment host disk_type must identify an SSD")
    if not isinstance(disk_model, str) or not disk_model.strip():
        raise ValueError("environment host disk_model is required")
    if target.get("cpu_count") != cpu_count:
        raise ValueError("metadata target.cpu_count differs from environment evidence")
    memory_gib = target.get("memory_gib")
    if (
        isinstance(memory_gib, bool)
        or not isinstance(memory_gib, (int, float))
        or float(memory_gib) > memory_bytes / GIB
    ):
        raise ValueError("metadata target.memory_gib exceeds environment evidence")
    if str(target.get("disk_type", "")).casefold() != disk_type.casefold():
        raise ValueError("metadata target.disk_type differs from environment evidence")

    _exact_keys(
        topology,
        {"web", "worker", "postgres", "same_host", "candidate_build_digest", "services"},
        "environment topology",
    )
    if not all(topology.get(field) is True for field in ("web", "worker", "postgres", "same_host")):
        raise ValueError("environment topology must prove Web, Worker and PostgreSQL on one host")
    if topology.get("candidate_build_digest") != build_digest:
        raise ValueError("environment topology candidate digest differs")
    services = topology.get("services")
    if not isinstance(services, dict) or set(services) != {"web", "worker", "postgres"}:
        raise ValueError("environment topology service evidence is incomplete")
    for role, service in services.items():
        if not isinstance(service, dict) or set(service) != {"service", "container_id", "image_id"}:
            raise ValueError(f"environment topology {role} service evidence is invalid")
        if not all(isinstance(service.get(field), str) and service[field] for field in service):
            raise ValueError(f"environment topology {role} service values are invalid")
        if re.fullmatch(r"sha256:[0-9a-f]{64}", service["image_id"]) is None:
            raise ValueError(f"environment topology {role} image ID is invalid")
    expected_image = f"sha256:{build_digest}"
    if services["web"]["image_id"] != expected_image or services["worker"]["image_id"] != expected_image:
        raise ValueError("environment topology Web or Worker image differs from candidate")

    _exact_keys(
        workload,
        {
            "schema_version",
            "source_revision",
            "build_digest",
            "generator",
            "content_sha256",
            "benchmark",
            "payload_file_count",
        },
        "workload manifest",
    )
    if workload.get("schema_version") != 1:
        raise ValueError("workload manifest schema_version must be 1")
    if workload.get("generator") != "scripts/performance_benchmark.py":
        raise ValueError("workload manifest generator is not the approved generator")
    if workload.get("source_revision") != source_revision or workload.get(
        "build_digest"
    ) != build_digest:
        raise ValueError("workload manifest candidate binding differs")
    _sha(workload.get("content_sha256"), "workload manifest.content_sha256")
    if _integer(
        workload.get("payload_file_count"), "workload manifest.payload_file_count"
    ) <= 0:
        raise ValueError("workload manifest.payload_file_count must be positive")
    if workload.get("benchmark") != benchmark:
        raise ValueError("workload manifest benchmark differs from metadata")
    if verify_workload_payload:
        from performance_benchmark import BenchmarkError, verify

        try:
            verified = verify(workload_path.parent)
        except BenchmarkError as exc:
            raise ValueError("workload payload verification failed") from exc
        if verified != workload:
            raise ValueError("verified workload manifest differs")

    return environment, environment_hash, workload, workload_hash


def validate_embedded_performance_evidence(
    raw: dict[str, Any],
    *,
    environment: dict[str, Any],
    environment_hash: str,
    workload: dict[str, Any],
    workload_hash: str,
) -> None:
    expected = {
        "environment_evidence": environment,
        "environment_evidence_sha256": environment_hash,
        "workload_manifest": workload,
        "workload_manifest_sha256": workload_hash,
    }
    if any(raw.get(field) != value for field, value in expected.items()):
        raise ValueError("raw evidence environment or workload binding differs")
