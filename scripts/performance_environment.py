#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

GIB = 1024**3
HEX = re.compile(r"[0-9a-f]{64}")


class EnvironmentError(RuntimeError):
    pass


def _run(command: list[str]) -> str:
    try:
        completed = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EnvironmentError(f"command unavailable: {command[0]}") from exc
    if completed.returncode != 0:
        raise EnvironmentError(
            f"command failed ({' '.join(command)}): {completed.stderr[-500:].strip()}"
        )
    return completed.stdout


def _digest(value: str, name: str, lengths: tuple[int, ...]) -> str:
    if len(value) not in lengths or re.fullmatch(r"[0-9a-f]+", value) is None:
        raise EnvironmentError(f"{name} must be a lowercase hexadecimal digest")
    return value


def _docker_info() -> tuple[int, int]:
    try:
        value = json.loads(_run(["docker", "info", "--format", "{{json .}} "]))
    except json.JSONDecodeError as exc:
        raise EnvironmentError("docker info did not return JSON") from exc
    if not isinstance(value, dict):
        raise EnvironmentError("docker info must return an object")
    cpu_count = value.get("NCPU")
    memory_bytes = value.get("MemTotal")
    if (
        isinstance(cpu_count, bool)
        or not isinstance(cpu_count, int)
        or isinstance(memory_bytes, bool)
        or not isinstance(memory_bytes, int)
    ):
        raise EnvironmentError("docker info is missing CPU or memory capacity")
    if cpu_count < 8 or memory_bytes < 16 * GIB:
        raise EnvironmentError("Docker daemon is below 8 CPU or 16 GiB")
    return cpu_count, memory_bytes


def _disk() -> tuple[str, str]:
    if platform.system() == "Darwin":
        output = _run(["diskutil", "info", "/"])
        solid_state = re.search(r"^\s*Solid State:\s*(.+)$", output, re.MULTILINE)
        model = re.search(
            r"^\s*(?:Device / Media Name|Media Name):\s*(.+)$", output, re.MULTILINE
        )
        if solid_state is None or solid_state.group(1).strip().casefold() != "yes":
            raise EnvironmentError("Docker host root filesystem is not on an SSD")
        return "SSD", model.group(1).strip() if model else "Apple internal SSD"
    source = _run(["findmnt", "-n", "-o", "SOURCE", "/"]).strip()
    if not source:
        raise EnvironmentError("root filesystem device is unavailable")
    output = _run(["lsblk", "-ndo", "ROTA,MODEL", source]).strip()
    match = re.match(r"^([01])\s*(.*)$", output)
    if match is None or match.group(1) != "0":
        raise EnvironmentError("Docker host root filesystem is not on an SSD")
    return "SSD", match.group(2).strip() or source


def _container_id(compose: list[str], service: str) -> str:
    identifiers = [item for item in _run([*compose, "ps", "-q", service]).split() if item]
    if len(identifiers) != 1:
        raise EnvironmentError(f"Compose service {service} must have exactly one container")
    return identifiers[0]


def _container(container_id: str) -> dict[str, Any]:
    try:
        values = json.loads(_run(["docker", "inspect", container_id]))
    except json.JSONDecodeError as exc:
        raise EnvironmentError("docker inspect did not return JSON") from exc
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        raise EnvironmentError("docker inspect must return one container")
    return values[0]


def collect(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _digest(args.source_revision, "source_revision", (40, 64))
    build_digest = _digest(args.build_digest, "build_digest", (64,))
    cpu_count, memory_bytes = _docker_info()
    disk_type, disk_model = _disk()
    compose = ["docker", "compose", "-f", str(args.compose_file.resolve())]
    if args.project_name:
        compose.extend(["-p", args.project_name])
    services: dict[str, dict[str, Any]] = {}
    for role, name in (
        ("web", args.web_service),
        ("worker", args.worker_service),
        ("postgres", args.postgres_service),
    ):
        container = _container(_container_id(compose, name))
        state = container.get("State")
        image = container.get("Image")
        if not isinstance(state, dict) or state.get("Running") is not True:
            raise EnvironmentError(f"Compose service {name} is not running")
        if not isinstance(image, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None:
            raise EnvironmentError(f"Compose service {name} has no immutable image ID")
        services[role] = {"service": name, "container_id": str(container.get("Id", "")), "image_id": image}
    expected_image = f"sha256:{build_digest}"
    if services["web"]["image_id"] != expected_image or services["worker"]["image_id"] != expected_image:
        raise EnvironmentError("Web or Worker image ID differs from the candidate build digest")
    return {
        "schema_version": 1,
        "collector": "scripts/performance_environment.py",
        "source_revision": source_revision,
        "build_digest": build_digest,
        "host": {
            "cpu_count": cpu_count,
            "memory_bytes": memory_bytes,
            "disk_type": disk_type,
            "disk_model": disk_model,
        },
        "topology": {
            "web": True,
            "worker": True,
            "postgres": True,
            "same_host": True,
            "candidate_build_digest": build_digest,
            "services": services,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect immutable P5 hardware and Compose topology evidence"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--build-digest", required=True)
    parser.add_argument("--compose-file", type=Path, required=True)
    parser.add_argument("--project-name")
    parser.add_argument("--web-service", default="web")
    parser.add_argument("--worker-service", default="worker")
    parser.add_argument("--postgres-service", default="postgres")
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.parent.is_symlink() or not args.output.parent.is_dir():
            raise EnvironmentError("output must be a new file in an existing regular directory")
        if args.compose_file.is_symlink() or not args.compose_file.is_file():
            raise EnvironmentError("compose file must be an existing regular file")
        evidence = collect(args)
        payload = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode()
        args.output.write_bytes(payload)
        print(json.dumps(evidence, sort_keys=True))
        return 0
    except (EnvironmentError, OSError, TypeError, ValueError) as exc:
        print(f"performance environment collection failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
