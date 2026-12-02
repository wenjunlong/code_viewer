from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from performance_benchmark import generate

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "scripts" / "performance_acceptance.py"


def _metadata(workspace: Path) -> dict[str, object]:
    source_revision = "a" * 64
    build_digest = "b" * 64
    benchmark = {
        "java_lines": 100_000,
        "source_files": 3_000,
        "code_symbols": 30_000,
        "tool_relations": 150_000,
        "tables": 300,
        "columns": 5_000,
        "constraints_indexes": 1_500,
        "major_flows": 20,
        "core_objects": 50,
    }
    environment = workspace / "environment.json"
    workload_root = workspace / "benchmark"
    environment.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "collector": "scripts/performance_environment.py",
                "source_revision": source_revision,
                "build_digest": build_digest,
                "host": {
                    "cpu_count": 8,
                    "memory_bytes": 16 * 1024**3,
                    "disk_type": "SSD",
                    "disk_model": "contract-ssd",
                },
                "topology": {
                    "web": True,
                    "worker": True,
                    "postgres": True,
                    "same_host": True,
                    "candidate_build_digest": build_digest,
                    "services": {
                        "web": {"service": "web", "container_id": "web-id", "image_id": f"sha256:{build_digest}"},
                        "worker": {"service": "worker", "container_id": "worker-id", "image_id": f"sha256:{build_digest}"},
                        "postgres": {"service": "postgres", "container_id": "postgres-id", "image_id": f"sha256:{'d' * 64}"},
                    },
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    generated = generate(
        workload_root,
        source_revision=source_revision,
        build_digest=build_digest,
    )
    benchmark = generated["benchmark"]
    workload = workload_root / "benchmark-manifest.json"
    return {
        "source_revision": source_revision,
        "build_digest": build_digest,
        "model_config_hash": "d" * 64,
        "target": {
            "cpu_count": 8,
            "memory_gib": 16,
            "disk_type": "SSD",
            "topology": "Web, Worker and PostgreSQL on one host",
        },
        "benchmark": benchmark,
        "environment_evidence_file": str(environment),
        "environment_evidence_sha256": hashlib.sha256(environment.read_bytes()).hexdigest(),
        "workload_manifest_file": str(workload),
        "workload_manifest_sha256": hashlib.sha256(workload.read_bytes()).hexdigest(),
    }


RUNNER = r'''#!/usr/bin/env python3
import argparse, hashlib, json, os
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--scenario", required=True)
p.add_argument("--run-index", type=int, required=True)
p.add_argument("--metadata-file", required=True)
a = p.parse_args()
metadata = json.loads(Path(a.metadata_file).read_text())
environment = json.loads(Path(metadata["environment_evidence_file"]).read_text())
workload = json.loads(Path(metadata["workload_manifest_file"]).read_text())
values = {
  "initial-deterministic": {"duration_seconds": 100, "cpu_peak_percent": 500, "memory_peak_bytes": 1000000, "errors": 0},
  "initial-model": {"duration_seconds": 100, "within_budget": True, "provider_latency_seconds": 1, "errors": 0},
  "small-update": {"changed_files": 10, "duration_seconds": 100, "semantic_match": True, "errors": 0},
  "constraint-update": {"changed_constraints": 1, "duration_seconds": 100, "semantic_match": True, "errors": 0},
  "page-read": {"concurrency": 10, "p95_ms": 100, "p99_ms": 200, "error_rate": 0},
  "evidence-read": {"p95_ms": 100, "response_bytes_max": 1000, "error_rate": 0},
  "publication": {"p95_ms": 100, "max_ms": 200, "rollback_count": 0},
  "worker-takeover": {"recovery_seconds": 30, "duplicate_publications": 0},
  "background-availability": {"requests": 100, "error_rate": 0, "version_mixes": 0},
  "retained-capacity": {"publications": 20, "database_bytes": 1000, "artifact_bytes": 1000, "joern_cache_excluded": True},
}
if os.environ.get("CONTRACT_FAIL") == a.scenario:
    if a.scenario == "page-read": values[a.scenario]["p95_ms"] = 400
evidence = Path(os.environ["CONTRACT_EVIDENCE_DIR"]) / f"{a.scenario}-{a.run_index}.json"
evidence.parent.mkdir(parents=True, exist_ok=True)
raw = {
    "schema_version": 1,
    "scenario": a.scenario,
    "run_index": a.run_index,
    "source_revision": metadata["source_revision"],
    "build_digest": metadata["build_digest"],
    "environment_evidence": environment,
    "environment_evidence_sha256": metadata["environment_evidence_sha256"],
    "workload_manifest": workload,
    "workload_manifest_sha256": metadata["workload_manifest_sha256"],
    "samples": values[a.scenario],
    "normalized_result": values[a.scenario],
}
if a.scenario == "initial-model":
    raw["model_config_hash"] = metadata["model_config_hash"]
payload = (json.dumps(raw, sort_keys=True) + "\n").encode()
evidence.write_bytes(payload)
digest = hashlib.sha256(payload).hexdigest()
if os.environ.get("CONTRACT_TAMPER") == a.scenario:
    evidence.write_text("{\"tampered\":true}\n")
if os.environ.get("CONTRACT_RAW_DISAGREES") == a.scenario:
    raw = json.loads(payload)
    raw["normalized_result"]["p95_ms"] = 400
    payload = (json.dumps(raw, sort_keys=True) + "\n").encode()
    evidence.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
values[a.scenario]["raw_evidence_path"] = str(evidence)
values[a.scenario]["raw_evidence_sha256"] = digest
print(json.dumps(values[a.scenario]))
'''


def _run(*arguments: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ENTRYPOINT), *arguments],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_performance_contract_") as temporary:
        workspace = Path(temporary)
        metadata = workspace / "metadata.json"
        runner = workspace / "runner.py"
        metadata_value = _metadata(workspace)
        metadata.write_text(json.dumps(metadata_value), encoding="utf-8")
        runner.write_text(RUNNER, encoding="utf-8")
        runner.chmod(0o700)
        environment = os.environ | {
            "CONTRACT_EVIDENCE_DIR": str(workspace / "runner-evidence")
        }

        passed = _run(
            "--scenario", "all", "--report-dir", str(workspace / "passed"),
            "--runner", str(runner), "--metadata-file", str(metadata),
            env=environment,
        )
        if passed.returncode != 0:
            raise AssertionError(passed.stderr or passed.stdout)
        summary = json.loads((workspace / "passed" / "summary.json").read_text())
        expected = {
            "schema_version": 1,
            "status": "passed",
            "scenario_count": 10,
            "passed": 10,
            "failed": 0,
            "source_revision": "a" * 64,
            "build_digest": "b" * 64,
            "environment_evidence_sha256": metadata_value["environment_evidence_sha256"],
            "workload_manifest_sha256": metadata_value["workload_manifest_sha256"],
        }
        if summary != expected:
            raise AssertionError(summary)

        failure_env = environment.copy()
        failure_env["CONTRACT_FAIL"] = "page-read"
        failed = _run(
            "--scenario", "page-read", "--report-dir", str(workspace / "failed"),
            "--runner", str(runner), "--metadata-file", str(metadata), env=failure_env,
        )
        if failed.returncode != 1:
            raise AssertionError(f"threshold failure returned {failed.returncode}")

        tamper_env = environment | {"CONTRACT_TAMPER": "page-read"}
        tampered = _run(
            "--scenario", "page-read", "--report-dir", str(workspace / "tampered"),
            "--runner", str(runner), "--metadata-file", str(metadata), env=tamper_env,
        )
        if tampered.returncode != 1 or "SHA-256 differs" not in tampered.stderr:
            raise AssertionError("tampered raw performance evidence was accepted")

        disagreement_env = environment | {"CONTRACT_RAW_DISAGREES": "page-read"}
        disagreement = _run(
            "--scenario", "page-read", "--report-dir", str(workspace / "disagreement"),
            "--runner", str(runner), "--metadata-file", str(metadata), env=disagreement_env,
        )
        if disagreement.returncode != 1 or "normalized result differs" not in disagreement.stderr:
            raise AssertionError("runner-reported pass over failing raw evidence was accepted")

        environment_path = Path(str(metadata_value["environment_evidence_file"]))
        original_environment = environment_path.read_text(encoding="utf-8")
        environment_path.write_text('{"tampered":true}\n', encoding="utf-8")
        environment_tamper = _run(
            "--scenario", "page-read", "--report-dir", str(workspace / "environment-tamper"),
            "--runner", str(runner), "--metadata-file", str(metadata), env=environment,
        )
        if environment_tamper.returncode != 2 or "SHA-256 differs" not in environment_tamper.stderr:
            raise AssertionError("tampered environment evidence was accepted")
        environment_path.write_text(original_environment, encoding="utf-8")

        workload_root = Path(str(metadata_value["workload_manifest_file"])).parent
        java_source = next(workload_root.rglob("*.java"))
        java_source.write_text(
            java_source.read_text(encoding="utf-8") + "// tampered\n",
            encoding="utf-8",
        )
        workload_tamper = _run(
            "--scenario", "page-read", "--report-dir", str(workspace / "workload-tamper"),
            "--runner", str(runner), "--metadata-file", str(metadata), env=environment,
        )
        if workload_tamper.returncode != 2 or "workload payload verification failed" not in workload_tamper.stderr:
            raise AssertionError("tampered benchmark workload was accepted")

        not_run = _run(
            "--scenario", "all", "--report-dir", str(workspace / "not-run")
        )
        if not_run.returncode != 3:
            raise AssertionError(f"missing external input returned {not_run.returncode}")
        if len(list((workspace / "not-run").glob("*.json"))) != 10:
            raise AssertionError("all ten missing gates must have not-run reports")

    print(json.dumps({"contract_scenarios": 7, "environment_tamper_rejected": True, "performance_gates": 10, "raw_disagreement_rejected": True, "status": "passed", "tamper_rejected": True, "workload_tamper_rejected": True}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
