from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "production_performance_runner.py"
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
PROBE = r"""import json, os
values = {
    "initial-deterministic": {"cpu_peak_percent": 700, "memory_peak_bytes": 1000000, "errors": 0},
    "initial-model": {"within_budget": True, "provider_latency_seconds": 2.5, "errors": 0},
    "small-update": {"changed_files": 3, "duration_seconds": 12.25, "semantic_match": True, "errors": 0},
    "constraint-update": {"changed_constraints": 1, "duration_seconds": 7.5, "semantic_match": True, "errors": 0},
    "page-read": {"concurrency": 10, "latencies_ms": [10, 20, 30], "statuses": [200, 200, 503]},
    "evidence-read": {"latencies_ms": [11, 22], "statuses": [200, 200], "response_bytes": [100, 250]},
    "publication": {"latencies_ms": [100, 200, 300], "rollback_count": 0},
    "worker-takeover": {"recovery_seconds": 33.25, "duplicate_publications": 0},
    "background-availability": {
        "statuses": [200, 200, 200],
        "publication_sequences": [10, 10, 11],
        "response_version_mixes": [False, False, False],
    },
    "retained-capacity": {
        "publications": 20,
        "database_bytes": 1000,
        "artifact_bytes": 2000,
        "joern_cache_excluded": True,
    },
}
result = values[os.environ["A_SYSTEM_PERFORMANCE_SCENARIO"]]
if os.environ.get("A_SYSTEM_PROBE_EXTRA"):
    result["unexpected_secret"] = "must-not-be-persisted"
print(json.dumps(result))
"""


def _run(
    scenario: str, metadata: Path, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(RUNNER),
            "--scenario",
            scenario,
            "--run-index",
            "1",
            "--metadata-file",
            str(metadata),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="a_system_production_performance_runner_"
    ) as value:
        workspace = Path(value)
        probe = workspace / "probe.py"
        probe.write_text(PROBE, encoding="utf-8")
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
        environment_evidence = workspace / "environment.json"
        environment_evidence.write_text(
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
        workload_manifest = workspace / "workload.json"
        workload_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "generator": "scripts/performance_benchmark.py",
                    "source_revision": source_revision,
                    "build_digest": build_digest,
                    "content_sha256": "c" * 64,
                    "benchmark": benchmark,
                    "payload_file_count": 1,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        metadata_value = {
            "source_revision": source_revision,
            "build_digest": build_digest,
            "model_config_hash": "e" * 64,
            "target": {
                "cpu_count": 8,
                "memory_gib": 16,
                "disk_type": "SSD",
                "topology": "Web, Worker and PostgreSQL on one host",
            },
            "benchmark": benchmark,
            "environment_evidence_file": str(environment_evidence),
            "environment_evidence_sha256": hashlib.sha256(
                environment_evidence.read_bytes()
            ).hexdigest(),
            "workload_manifest_file": str(workload_manifest),
            "workload_manifest_sha256": hashlib.sha256(
                workload_manifest.read_bytes()
            ).hexdigest(),
        }
        metadata = workspace / "metadata.json"
        metadata.write_text(json.dumps(metadata_value), encoding="utf-8")
        config = workspace / "config.json"
        config.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    **metadata_value,
                    "model_config_hash": "e" * 64,
                    "evidence_dir": str(workspace / "evidence"),
                    "scenarios": {
                        scenario: {
                            "command": [sys.executable, str(probe)],
                            "timeout_seconds": 10,
                        }
                        for scenario in SCENARIOS
                    },
                }
            ),
            encoding="utf-8",
        )
        environment = os.environ | {"A_SYSTEM_PERFORMANCE_CONFIG_FILE": str(config)}
        results = {}
        for scenario in SCENARIOS:
            completed = _run(scenario, metadata, environment)
            if completed.returncode != 0:
                raise AssertionError(completed.stderr or completed.stdout)
            results[scenario] = json.loads(completed.stdout)
        page_metrics = {
            key: value
            for key, value in results["page-read"].items()
            if not key.startswith("raw_evidence_")
        }
        if page_metrics != {
            "concurrency": 10,
            "error_rate": 0.33333333,
            "p95_ms": 30.0,
            "p99_ms": 30.0,
        }:
            raise AssertionError(results["page-read"])
        if results["evidence-read"]["response_bytes_max"] != 250:
            raise AssertionError(results["evidence-read"])
        if results["background-availability"]["version_mixes"] != 0:
            raise AssertionError(results["background-availability"])
        if results["small-update"]["duration_seconds"] != 12.25 or results[
            "constraint-update"
        ]["duration_seconds"] != 7.5:
            raise AssertionError("runner replaced probe-scoped update duration")
        if results["worker-takeover"]["recovery_seconds"] != 33.25:
            raise AssertionError("runner replaced kill-to-recovery duration")
        evidence = list((workspace / "evidence").glob("*.json"))
        if len(evidence) != len(SCENARIOS):
            raise AssertionError("one raw observation is required for every scenario")
        for result in results.values():
            evidence_path = Path(result["raw_evidence_path"])
            if not evidence_path.is_file():
                raise AssertionError("runner did not return an existing raw evidence path")
            if result["raw_evidence_sha256"] != hashlib.sha256(
                evidence_path.read_bytes()
            ).hexdigest():
                raise AssertionError("runner raw evidence hash differs")
            raw = json.loads(evidence_path.read_text(encoding="utf-8"))
            if raw.get("environment_evidence_sha256") != metadata_value[
                "environment_evidence_sha256"
            ] or raw.get("workload_manifest_sha256") != metadata_value[
                "workload_manifest_sha256"
            ]:
                raise AssertionError("runner did not bind environment and workload evidence")
        model_raw = json.loads(
            Path(results["initial-model"]["raw_evidence_path"]).read_text(encoding="utf-8")
        )
        if model_raw.get("model_config_hash") != metadata_value["model_config_hash"]:
            raise AssertionError("model runner did not bind model_config_hash")

        page_evidence = Path(results["page-read"]["raw_evidence_path"])
        page_evidence.unlink()
        extra = _run(
            "page-read",
            metadata,
            environment | {"A_SYSTEM_PROBE_EXTRA": "1"},
        )
        if extra.returncode != 1 or "extra=['unexpected_secret']" not in extra.stderr:
            raise AssertionError("extra probe field was not rejected")
        if page_evidence.exists():
            raise AssertionError("rejected probe observation was persisted")

        missing = _run("page-read", metadata, os.environ.copy())
        if missing.returncode != 3 or "not-run:" not in missing.stderr:
            raise AssertionError("missing production config did not fail closed")
        mismatched = json.loads(config.read_text(encoding="utf-8"))
        mismatched["build_digest"] = "c" * 64
        config.write_text(json.dumps(mismatched), encoding="utf-8")
        mismatch = _run("page-read", metadata, environment)
        if mismatch.returncode != 3 or "does not match" not in mismatch.stderr:
            raise AssertionError("candidate mismatch did not fail closed")

    print(
        json.dumps(
            {
                "candidate_mismatch_rejected": True,
                "extra_observation_rejected": True,
                "missing_config_not_run": True,
                "production_runner_scenarios": len(SCENARIOS),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
