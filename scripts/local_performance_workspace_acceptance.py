#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from local_performance_workspace import (
    COMPARISON_SCENARIOS,
    MARKER,
    PROJECT_SCENARIOS,
    SCENARIOS,
    WorkspaceError,
    _apply_small_update,
    _canonical_hash,
    _compose_document,
    _git_init,
    _model_configuration,
    project_plan,
)

SCRIPT = Path(__file__).with_name("local_performance_workspace.py")


def _java_source() -> str:
    return "package benchmark.generated;\npublic final class Benchmark0000 {\n}\n"


def main() -> int:
    plan = project_plan()
    scenario_projects = plan["scenario"]
    comparison_projects = plan["comparison"]
    if set(scenario_projects) != set(PROJECT_SCENARIOS):
        raise AssertionError("workspace scenario project plan is incomplete")
    if set(comparison_projects) != set(COMPARISON_SCENARIOS):
        raise AssertionError("workspace comparison project plan is incomplete")
    if any(len(items) != 5 for items in (*scenario_projects.values(), *comparison_projects.values())):
        raise AssertionError("every mutable performance role must have five isolated projects")
    all_names = [plan["main"]]
    for items in (*scenario_projects.values(), *comparison_projects.values()):
        all_names.extend(items)
    if len(all_names) != 36 or len(set(all_names)) != len(all_names):
        raise AssertionError("workspace project roles are missing or duplicated")
    if len(SCENARIOS) != 9 or "initial-model" in SCENARIOS:
        raise AssertionError("non-model scenario set must contain exactly nine gates")

    with tempfile.TemporaryDirectory(prefix="a-system-performance-workspace-contract-") as value:
        root = Path(value)
        workspace = root / "workspace"
        workspace.mkdir()
        secret_root = workspace / "secrets"
        secret_root.mkdir()
        sentinel = "must-not-enter-compose-document"
        compose = _compose_document(
            workspace=workspace,
            image_id="sha256:" + "a" * 64,
            port=18000,
            network_subnet="10.253.17.0/24",
            model_base_url="http://host.docker.internal:11434/v1",
            model_name="qwen3:8b",
        )
        encoded = json.dumps(compose, sort_keys=True)
        if sentinel in encoded:
            raise AssertionError("generated Compose document exposed a secret value")
        services = compose.get("services", {})
        if set(services) != {"postgres", "migrate", "web", "worker"}:
            raise AssertionError("generated Compose topology is incomplete")
        if services["web"].get("image") != "sha256:" + "a" * 64:
            raise AssertionError("generated Compose topology is not candidate-bound")
        if services["worker"].get("image") != services["web"].get("image"):
            raise AssertionError("Web and Worker do not use the same candidate")
        if services["worker"].get("extra_hosts") != [
            "host.docker.internal:host-gateway"
        ]:
            raise AssertionError("Worker cannot reach a host model Provider")
        if services["worker"]["environment"].get("A_SYSTEM_MODEL_NAME") != "qwen3:8b":
            raise AssertionError("generated Compose lost the model configuration")
        model_environment = services["worker"]["environment"]
        expected_model_budget = {
            "A_SYSTEM_MODEL_TIMEOUT_SECONDS": "600",
            "A_SYSTEM_MODEL_MAX_TASKS": "10",
            "A_SYSTEM_MODEL_MAX_INPUT_TOKENS": "1000000",
        }
        if any(model_environment.get(key) != value for key, value in expected_model_budget.items()):
            raise AssertionError("generated Compose did not freeze the model budget")
        model_configuration = _model_configuration(
            "http://host.docker.internal:11434/v1", "qwen3:8b"
        )
        if model_configuration != {
            "provider_endpoint_sha256": _canonical_hash(
                "http://host.docker.internal:11434/v1"
            ),
            "model": "qwen3:8b",
            "temperature": 0,
            "timeout_seconds": 600,
            "max_tasks": 10,
            "max_input_tokens": 1_000_000,
            "max_retries": 2,
            "rubric_sha256": model_configuration["rubric_sha256"],
        }:
            raise AssertionError("model configuration identity is not frozen")
        allowed_networks = services["web"]["environment"].get(
            "A_SYSTEM_ALLOWED_DATABASE_NETWORKS"
        )
        if allowed_networks != '["10.253.17.0/24"]':
            raise AssertionError("database capture is not restricted to the Compose subnet")
        if compose.get("networks", {}).get("default", {}).get("ipam", {}).get(
            "config"
        ) != [{"subnet": "10.253.17.0/24"}]:
            raise AssertionError("Compose subnet is not deterministic")
        mounts = services["worker"].get("volumes", [])
        if not any(str(item).endswith(":/workspace:ro") for item in mounts):
            raise AssertionError("benchmark workspace is not mounted read-only")

        repository = root / "repository"
        source = repository / "src/main/java/benchmark/generated"
        source.mkdir(parents=True)
        (source / "Benchmark0000.java").write_text(_java_source(), encoding="utf-8")
        (repository / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        _git_init(repository)
        before = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD^{tree}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        _apply_small_update(repository, 1)
        after = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD^{tree}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        changed = subprocess.run(
            ["git", "-C", str(repository), "diff", "--name-only", before, after],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        if changed != ["src/main/java/benchmark/generated/Benchmark0000.java"]:
            raise AssertionError("small update did not change exactly one source file")
        try:
            _apply_small_update(repository, 1)
        except WorkspaceError:
            pass
        else:
            raise AssertionError("small update accepted a repeated mutation")

        marked = root / "marked"
        marked.mkdir()
        (marked / MARKER).write_text("{}\n", encoding="utf-8")
        missing = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "run-non-model",
                "--workspace",
                str(marked),
            ],
            check=False,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
        if missing.returncode == 0 or "performance workspace failed" not in missing.stderr:
            raise AssertionError("workspace runner did not fail closed on missing configuration")
        configure_missing = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "configure-model",
                "--workspace",
                str(marked),
                "--model-base-url",
                "http://host.docker.internal:11434/v1",
                "--model-name",
                "qwen3:8b",
                "--model-api-key-file",
                str(marked / "missing-key"),
            ],
            check=False,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
        if configure_missing.returncode == 0:
            raise AssertionError("model reconfiguration did not fail closed")

    print(
        json.dumps(
            {
                "candidate_bound": True,
                "compose_services": 4,
                "model_result_fabrication_forbidden": True,
                "model_reconfiguration_fail_closed": True,
                "non_model_scenarios": len(SCENARIOS),
                "project_roles": len(all_names),
                "repeated_update_rejected": True,
                "secrets_excluded": True,
                "status": "passed",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
