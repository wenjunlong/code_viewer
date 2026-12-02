from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
AGGREGATOR = REPOSITORY_ROOT / "scripts" / "release_status.py"
SCHEMA = REPOSITORY_ROOT / "docs" / "schemas" / "release-status.schema.json"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _manifest(evidence_sha256: str, evidence_path: str) -> dict[str, Any]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    gate_ids = schema["$defs"]["gate"]["properties"]["gate_id"]["enum"]
    now = datetime.now(UTC)
    candidate = {
        "source_revision": _digest("source"),
        "build_digest": _digest("build"),
        "fixture_hash": _digest("fixture"),
        "tool_config_hash": _digest("tools"),
        "model_config_hash": _digest("model"),
    }
    gates = []
    for gate_id in gate_ids:
        gates.append(
            {
                "gate_id": gate_id,
                "requirement": f"acceptance requirement {gate_id}",
                "command": f"acceptance-command {gate_id}",
                "environment": "isolated acceptance workspace",
                "status": "passed",
                **candidate,
                "executed_at": now.isoformat(),
                "valid_until": (now + timedelta(days=1)).isoformat(),
                "tool_versions": {"acceptance": "1"},
                "evidence_path": evidence_path,
                "evidence_sha256": evidence_sha256,
                "owner": "release-owner",
                "provide_by": None,
                "input_or_secret": None,
                "scope": "scenario acceptance",
                "blocked_by": None,
            }
        )
    return {
        "schema_version": 1,
        "generated_at": now.isoformat(),
        "candidate": candidate,
        "gates": gates,
    }


def _run_case(
    root: Path,
    name: str,
    *,
    mutate: Callable[[dict[str, Any]], None] | None = None,
    tamper: bool = False,
    expected_exit: int,
    expected_status: str,
) -> None:
    case_root = root / name
    case_root.mkdir()
    evidence = case_root / "evidence.json"
    evidence.write_text('{"result":"passed"}\n', encoding="utf-8")
    manifest = _manifest(hashlib.sha256(evidence.read_bytes()).hexdigest(), evidence.name)
    if mutate is not None:
        mutate(manifest)
    manifest_path = case_root / "release-status.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    if tamper:
        evidence.write_text('{"result":"tampered"}\n', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(AGGREGATOR), str(manifest_path)],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != expected_exit:
        raise AssertionError(f"{name}: exit {result.returncode}, output={result.stdout}{result.stderr}")
    report = json.loads(result.stdout)
    if report["status"] != expected_status:
        raise AssertionError(f"{name}: unexpected status {report['status']}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_release_status_") as temporary_directory:
        root = Path(temporary_directory)
        _run_case(root, "all-passed", expected_exit=0, expected_status="passed")
        _run_case(
            root,
            "missing-gate",
            mutate=lambda value: value["gates"].pop(),
            expected_exit=1,
            expected_status="invalid",
        )

        def expire(value: dict[str, Any]) -> None:
            gate = value["gates"][0]
            gate["executed_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
            gate["valid_until"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()

        _run_case(
            root,
            "expired-evidence",
            mutate=expire,
            expected_exit=1,
            expected_status="not-passed",
        )
        _run_case(
            root,
            "tampered-evidence",
            tamper=True,
            expected_exit=1,
            expected_status="not-passed",
        )

        def mix_revision(value: dict[str, Any]) -> None:
            value["gates"][1]["source_revision"] = _digest("different-source")

        _run_case(
            root,
            "mixed-candidate",
            mutate=mix_revision,
            expected_exit=1,
            expected_status="invalid",
        )

        def block(value: dict[str, Any]) -> None:
            gate = value["gates"][-1]
            gate.update(
                {
                    "status": "blocked",
                    "executed_at": None,
                    "valid_until": None,
                    "evidence_path": None,
                    "evidence_sha256": None,
                    "blocked_by": "external participant window",
                }
            )

        _run_case(
            root,
            "blocked-external-gate",
            mutate=block,
            expected_exit=1,
            expected_status="not-passed",
        )

        def remove_tool_versions(value: dict[str, Any]) -> None:
            value["gates"][0]["tool_versions"] = {}

        _run_case(
            root,
            "missing-tool-versions",
            mutate=remove_tool_versions,
            expected_exit=1,
            expected_status="invalid",
        )

        def leave_environment_unassigned(value: dict[str, Any]) -> None:
            value["gates"][0]["environment"] = "not assigned"

        _run_case(
            root,
            "unassigned-passing-environment",
            mutate=leave_environment_unassigned,
            expected_exit=1,
            expected_status="invalid",
        )
    print(
        json.dumps(
            {
                "release_status_scenarios": 8,
                "all_passed_exit": 0,
                "fail_closed_cases": 7,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
