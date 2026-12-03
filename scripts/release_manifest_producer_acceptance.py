from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from performance_acceptance import _summarize, _validate_run
from release_manifest_producer import _subject_dependencies
from release_status_init import GATES
from repository_gate_decision import REQUIRED_FILES, REQUIRED_GRAPH_SPECS, sha256

ROOT = Path(__file__).resolve().parents[1]
INITIALIZER = ROOT / "scripts" / "release_status_init.py"
PRODUCER = ROOT / "scripts" / "release_manifest_producer.py"
AGGREGATOR = ROOT / "scripts" / "release_status.py"
ASSEMBLER = ROOT / "scripts" / "assemble_release_evidence.py"
LOCAL_RUNNER = ROOT / "scripts" / "local_release_runner.py"


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _model_report(now: datetime) -> dict[str, object]:
    configuration = {
        "provider_endpoint_sha256": "1" * 64,
        "model": "acceptance-model",
        "temperature": 0,
        "timeout_seconds": 120,
        "max_tasks": 10,
        "max_input_tokens": 1_000_000,
        "max_retries": 2,
        "rubric_sha256": "2" * 64,
    }
    runs = []
    for index in range(1, 4):
        runs.append(
            {
                "run": index,
                "passed": True,
                "must_include": {"completion": True},
                "must_not_claim_violations": {},
                "useful_detail": {"limitations": True},
                "useful_detail_ratio": 1.0,
                "required_navigation": {"flow": True},
                "structured": {
                    "claim_count": 2,
                    "supported_claim_count": 2,
                    "distinct_evidence_count": 1,
                    "result_sha256": [f"{index}" * 64],
                },
                "model_run_count": 1,
                "model_run_statuses": ["succeeded"],
                "input_tokens": 100,
                "output_tokens": 50,
            }
        )
    return {
        "schema_version": 1,
        "started_at": (now - timedelta(seconds=10)).isoformat(),
        "finished_at": now.isoformat(),
        "provider_endpoint_sha256": configuration["provider_endpoint_sha256"],
        "model": configuration["model"],
        "configuration": configuration,
        "configuration_sha256": _canonical_hash(configuration),
        "rubric_sha256": configuration["rubric_sha256"],
        "runs": runs,
        "automated_pass": True,
    }


def _repository_decision(
    subject: Path, candidate: dict[str, str | None], gate_id: str
) -> dict[str, object]:
    files: dict[str, bytes] = {
        name: f"{gate_id} acceptance evidence: {name}\n".encode()
        for name in REQUIRED_FILES[gate_id]
    }
    if gate_id == "G02":
        package = {
            "name": "acceptance",
            "lockfileVersion": 3,
            "packages": {"": {"name": "acceptance"}},
        }
        files["package-lock.json"] = (json.dumps(package) + "\n").encode()
        files["dist-index.html"] = b'<html><script type="module" src="/assets/app.js"></script></html>\n'
        mock_specs = [
            {
                "title": title,
                "tests": [
                    {"projectName": project, "results": [{"status": "passed"}]}
                    for project in ("desktop", "mobile")
                ],
            }
            for title in sorted(REQUIRED_GRAPH_SPECS)
        ]
        mock_specs.append(
            {
                "title": "其余阅读旅程",
                "tests": [
                    {"projectName": project, "results": [{"status": "passed"}]}
                    for project in ("desktop", "mobile")
                    for _index in range(1)
                ],
            }
        )
        files["mock-results.json"] = (
            json.dumps({"suites": [{"specs": mock_specs}]}) + "\n"
        ).encode()
        files["real-api-results.json"] = (
            json.dumps(
                {
                    "suites": [
                        {
                            "specs": [
                                {
                                    "tests": [
                                        {
                                            "projectName": "",
                                            "results": [{"status": "passed"}],
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            )
            + "\n"
        ).encode()
    elif gate_id == "G03":
        for version in (14, 15, 16, 17):
            files[f"postgres-{version}-sql-audit.json"] = (
                json.dumps(
                    {
                        "business_select_count": 0,
                        "postgres_version": str(version),
                        "statement_count": 5,
                        "status": "passed",
                    }
                )
                + "\n"
            ).encode()
    elif gate_id == "G05":
        files["ready-outage.json"] = b'{"code":"database_not_ready"}\n'
        files["worker-recovery.json"] = b'{"job_id":1,"result":"failed:2"}\n'
        files["web-image-inspect.json"] = (
            json.dumps([{"Id": f"sha256:{candidate['build_digest']}"}]) + "\n"
        ).encode()
        files["graceful-shutdown.log"] = b'{"event":"web_stopping"}\n'
    elif gate_id == "G06":
        manifest = {
            "format_version": 1,
            "created_at": datetime.now(UTC).isoformat(),
            "database": {
                "file": "database.dump", "format": "postgresql-custom",
                "sha256": "1" * 64, "size_bytes": 100,
            },
            "artifacts": {
                "file": "artifacts.tar", "format": "pax-tar",
                "sha256": "2" * 64, "size_bytes": 200,
            },
            "tools": {"pg_dump": "pg_dump 17", "pg_restore": "pg_restore 17", "tar": "tar 1"},
        }
        files["backup-manifest.json"] = (
            json.dumps(manifest, sort_keys=True, indent=2) + "\n"
        ).encode()
        files["backup-manifest.sha256"] = (
            hashlib.sha256(files["backup-manifest.json"]).hexdigest() + "  manifest.json\n"
        ).encode()
        files["restore-result.json"] = (
            json.dumps(
                {
                    "actual_schema": True,
                    "artifacts_equal": True,
                    "backup_verified": True,
                    "current_and_history": True,
                    "database_equal": True,
                    "evidence_and_artifact_refs": True,
                    "feedback_issue_and_events": True,
                    "overwrite_refused": True,
                    "restore_completed": True,
                },
                sort_keys=True,
            )
            + "\n"
        ).encode()
    elif gate_id == "G07":
        files["summary.json"] = (
            json.dumps(
                {
                    "schema_version": 1,
                    "gate": "G07",
                    "status": "passed",
                    "reason": "acceptance",
                    "build_digest": candidate["build_digest"],
                }
            )
            + "\n"
        ).encode()
        files["python-audit.json"] = b'{"dependencies":[],"fixes":[]}\n'
        files["npm-audit.json"] = b'{"auditReportVersion":2,"metadata":{"vulnerabilities":{"high":0,"critical":0}}}\n'
        files["image-audit.json"] = b'{"SchemaVersion":2,"Results":[]}\n'
        files["image-sbom.cdx.json"] = b'{"bomFormat":"CycloneDX"}\n'
    declarations = []
    for name, content in sorted(files.items()):
        path = subject.parent / name
        path.write_bytes(content)
        declarations.append({"path": name, "sha256": sha256(path)})
    return {
        "schema_version": 1,
        "kind": "repository-gate-decision",
        "gate_id": gate_id,
        "status": "passed",
        "source_revision": candidate["source_revision"],
        "policy_command": GATES[gate_id][1],
        "executed_command": GATES[gate_id][1],
        "executed_at": (datetime.now(UTC) - timedelta(seconds=30)).isoformat(),
        "evidence": declarations,
    }


def _run(arguments: list[str], expected: int) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, str(PRODUCER), *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != expected:
        raise AssertionError(
            f"unexpected producer exit {result.returncode}: {result.stdout}{result.stderr}"
        )
    return result


def _update_arguments(
    manifest_path: Path,
    candidate: dict[str, str | None],
    gate: str,
    evidence: str,
    evidence_sha256: str,
    executed_at: str | None = None,
) -> list[str]:
    now = datetime.now(UTC)
    executed_at = executed_at or (now - timedelta(minutes=1)).isoformat()
    return [
        "update",
        str(manifest_path),
        "--gate",
        gate,
        "--source-revision",
        str(candidate["source_revision"]),
        "--build-digest",
        str(candidate["build_digest"]),
        "--fixture-hash",
        str(candidate["fixture_hash"]),
        "--tool-config-hash",
        str(candidate["tool_config_hash"]),
        "--model-config-hash",
        str(candidate["model_config_hash"] or "none"),
        "--environment",
        "local-automated acceptance",
        "--tool-version",
        f"python={platform.python_version()}",
        "--evidence",
        evidence,
        "--evidence-sha256",
        evidence_sha256,
        "--executed-at",
        executed_at,
        "--valid-until",
        (now + timedelta(days=1)).isoformat(),
    ]


def _gate_evidence(
    workspace: Path, candidate: dict[str, str | None], gate_id: str
) -> tuple[str, str, str]:
    root = workspace / "evidence" / gate_id
    subject = root / "subject" / "report.json"
    subject.parent.mkdir(parents=True, exist_ok=True)
    if gate_id == "G09":
        subject_value: dict[str, object] = _model_report(
            datetime.now(UTC) - timedelta(seconds=30)
        )
    elif gate_id.startswith("G11"):
        scenarios = {
            "G11a": ("initial-deterministic", {"duration_seconds": 100, "cpu_peak_percent": 500, "memory_peak_bytes": 1_000_000, "errors": 0}),
            "G11b": ("initial-model", {"duration_seconds": 100, "within_budget": True, "provider_latency_seconds": 1, "errors": 0}),
            "G11c": ("small-update", {"changed_files": 10, "duration_seconds": 100, "semantic_match": True, "errors": 0}),
            "G11d": ("constraint-update", {"changed_constraints": 1, "duration_seconds": 100, "semantic_match": True, "errors": 0}),
            "G11e": ("page-read", {"concurrency": 10, "p95_ms": 100, "p99_ms": 200, "error_rate": 0}),
            "G11f": ("evidence-read", {"p95_ms": 100, "response_bytes_max": 1000, "error_rate": 0}),
            "G11g": ("publication", {"p95_ms": 100, "max_ms": 200, "rollback_count": 0}),
            "G11h": ("worker-takeover", {"recovery_seconds": 30, "duplicate_publications": 0}),
            "G11i": ("background-availability", {"requests": 100, "error_rate": 0, "version_mixes": 0}),
            "G11j": ("retained-capacity", {"publications": 20, "database_bytes": 1000, "artifact_bytes": 1000, "joern_cache_excluded": True}),
        }
        scenario, metrics = scenarios[gate_id]
        environment_hash = "d" * 64
        workload_hash = "e" * 64
        raw_dir = subject.parent / "raw"
        raw_dir.mkdir(exist_ok=True)
        raw_runs = []
        for index in range(1, 6):
            raw_path = raw_dir / f"{scenario}-{index}.json"
            raw_value = {
                "schema_version": 1,
                "scenario": scenario,
                "run_index": index,
                "source_revision": candidate["source_revision"],
                "build_digest": candidate["build_digest"],
                "environment_evidence_sha256": environment_hash,
                "workload_manifest_sha256": workload_hash,
                "normalized_result": metrics,
            }
            if gate_id == "G11b":
                raw_value["model_config_hash"] = candidate["model_config_hash"]
            raw_path.write_text(
                json.dumps(raw_value, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            raw_runs.append(
                {
                    **metrics,
                    "raw_evidence_path": f"raw/{scenario}-{index}.json",
                    "raw_evidence_sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
                }
            )
        runs = [_validate_run(scenario, run) for run in raw_runs]
        canonical = json.dumps(runs, sort_keys=True, separators=(",", ":")).encode()
        subject_value = {
            "schema_version": 1,
            "scenario": scenario,
            "status": "passed",
            "executed_at": (datetime.now(UTC) - timedelta(seconds=30)).isoformat(),
            "source_revision": candidate["source_revision"],
            "build_digest": candidate["build_digest"],
            "target": {"cpu_count": 8, "memory_gib": 16, "disk_type": "SSD", "topology": "Web, Worker, PostgreSQL"},
            "benchmark": {"java_lines": 100_000, "source_files": 3_000, "code_symbols": 30_000, "tool_relations": 150_000, "tables": 300, "columns": 5_000, "constraints_indexes": 1_500, "major_flows": 20, "core_objects": 50},
            "environment_evidence_sha256": environment_hash,
            "workload_manifest_sha256": workload_hash,
            "runner": "production_performance_runner.py",
            "run_count": 5,
            "raw_runs_sha256": hashlib.sha256(canonical).hexdigest(),
            "raw_runs": runs,
            "summary": _summarize(runs),
        }
        if gate_id == "G11b":
            subject_value["model_config_hash"] = candidate["model_config_hash"]
    elif gate_id in REQUIRED_FILES:
        subject_value = _repository_decision(subject, candidate, gate_id)
    else:
        subject_value = {"gate_id": gate_id, "result": "passed"}
    if subject_value is not None:
        subject.write_text(json.dumps(subject_value) + "\n")
    subject_relative = subject.relative_to(workspace).as_posix()
    executed_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    attestation = {
        "schema_version": 1,
        "kind": "automated-gate-attestation",
        "gate_id": gate_id,
        "status": "passed",
        "candidate": candidate,
        "command": GATES[gate_id][1],
        "environment": "local-automated acceptance",
        "tool_versions": {"python": platform.python_version()},
        "executed_at": executed_at,
        "source": {
            "kind": "local-automated",
            "invocation_id": "local-producer-acceptance-100",
            "evidence_artifact": f"{gate_id}-evidence",
        },
        "subject": {
            "path": subject_relative,
            "sha256": hashlib.sha256(subject.read_bytes()).hexdigest(),
        },
    }
    path = root / "attestation.json"
    path.write_text(json.dumps(attestation, sort_keys=True) + "\n", encoding="utf-8")
    return (
        path.relative_to(workspace).as_posix(),
        hashlib.sha256(path.read_bytes()).hexdigest(),
        executed_at,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_release_producer_") as directory:
        workspace = Path(directory) / "workspace"
        evidence_dir = workspace / "evidence"
        evidence_dir.mkdir(parents=True)
        minimal_evidence = evidence_dir / "minimal.json"
        minimal_evidence.write_text('{"result":"passed"}\n', encoding="utf-8")
        minimal_hash = hashlib.sha256(minimal_evidence.read_bytes()).hexdigest()
        manifest = workspace / "release-status.json"
        environment = os.environ.copy()
        environment["A_SYSTEM_RELEASE_BUILD_DIGEST"] = "b" * 64
        environment["A_SYSTEM_RELEASE_MODEL_CONFIG_HASH"] = str(
            _model_report(datetime.now(UTC) - timedelta(seconds=30))["configuration_sha256"]
        )
        initialized = subprocess.run(
            [sys.executable, str(INITIALIZER), str(manifest)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if initialized.returncode != 0:
            raise AssertionError(initialized.stdout + initialized.stderr)
        initial_bytes = manifest.read_bytes()
        value = json.loads(initial_bytes)
        candidate = value["candidate"]
        image_archive = workspace / "image.tar.gz"
        image_archive.write_bytes(b"synthetic immutable release image archive\n")
        image_invocation = "local-producer-acceptance-100"
        image_tag = (
            f"a-system-local:{candidate['source_revision'][:12]}-"
            f"{hashlib.sha256(image_invocation.encode()).hexdigest()[:12]}"
        )
        image_steps = []
        image_commands = (
            (
                "build",
                [
                    "docker",
                    "build",
                    "--file",
                    str(ROOT / "backend" / "Dockerfile"),
                    "--target",
                    "final",
                    "--tag",
                    image_tag,
                    str(ROOT),
                ],
            ),
            ("inspect", ["docker", "image", "inspect", "--format", "{{.Id}}", image_tag]),
            (
                "save",
                [
                    "docker",
                    "image",
                    "save",
                    "--output",
                    image_archive.name,
                    f"sha256:{candidate['build_digest']}",
                ],
            ),
        )
        for name, command in image_commands:
            stdout = workspace / f"{name}.stdout.log"
            stderr = workspace / f"{name}.stderr.log"
            stdout.write_text(f"{name} acceptance output\n", encoding="utf-8")
            stderr.write_text("", encoding="utf-8")
            image_steps.append(
                {
                    "name": name,
                    "command": command,
                    "exit_code": 0,
                    "stdout": {"path": stdout.name, "sha256": hashlib.sha256(stdout.read_bytes()).hexdigest()},
                    "stderr": {"path": stderr.name, "sha256": hashlib.sha256(stderr.read_bytes()).hexdigest()},
                }
            )
        image_build_manifest = workspace / "image-build.json"
        image_build_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "local-image-build",
                    "source_revision": candidate["source_revision"],
                    "invocation_id": image_invocation,
                    "environment": "local-automated acceptance",
                    "tool_versions": {"docker": "Docker acceptance"},
                    "started_at": datetime.now(UTC).isoformat(),
                    "finished_at": datetime.now(UTC).isoformat(),
                    "steps": image_steps,
                    "image_id": f"sha256:{candidate['build_digest']}",
                    "archive": {
                        "path": image_archive.name,
                        "sha256": hashlib.sha256(image_archive.read_bytes()).hexdigest(),
                        "size_bytes": image_archive.stat().st_size,
                    },
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        image_descriptor = workspace / "release-image.json"
        image_descriptor.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "release-image-artifact",
                    "source_revision": candidate["source_revision"],
                    "build_digest": candidate["build_digest"],
                    "image_id": f"sha256:{candidate['build_digest']}",
                    "archive_path": image_archive.name,
                    "archive_sha256": hashlib.sha256(image_archive.read_bytes()).hexdigest(),
                    "archive_size_bytes": image_archive.stat().st_size,
                    "producer_kind": "local-automated",
                    "invocation_id": image_invocation,
                    "build_manifest": image_build_manifest.name,
                    "build_manifest_sha256": hashlib.sha256(
                        image_build_manifest.read_bytes()
                    ).hexdigest(),
                    "artifact_name": "release-candidate-image",
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        first_gate = value["gates"][0]["gate_id"]
        gate_evidence = {
            gate_id: _gate_evidence(workspace, candidate, gate_id)
            for gate_id in [gate["gate_id"] for gate in value["gates"]]
        }
        runner_root = workspace / "runner-acceptance"
        runner_root.mkdir()
        first_attestation = json.loads(
            (workspace / gate_evidence[first_gate][0]).read_text(encoding="utf-8")
        )
        runner_manifest = runner_root / "run.json"
        runner_result = subprocess.run(
            [
                sys.executable,
                str(LOCAL_RUNNER),
                "--workspace",
                str(workspace),
                "--output",
                str(runner_manifest),
                "--release-manifest",
                str(manifest),
                "--invocation-id",
                "local-runner-acceptance-100",
                "--gate",
                first_gate,
                "--subject",
                f"{first_gate}={first_attestation['subject']['path']}",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if runner_result.returncode != 0:
            raise AssertionError(runner_result.stdout + runner_result.stderr)
        actual_run = json.loads(runner_manifest.read_text(encoding="utf-8"))
        if (
            actual_run.get("kind") != "local-release-run"
            or actual_run.get("candidate") != candidate
            or len(actual_run.get("gates", [])) != 1
            or actual_run["gates"][0].get("gate_id") != first_gate
            or actual_run["gates"][0].get("exit_code") != 0
            or actual_run["gates"][0].get("subject") != first_attestation["subject"]
        ):
            raise AssertionError("local release runner did not record the executed gate")
        overwrite_root = workspace / "runner-overwrite-acceptance"
        overwrite_root.mkdir()
        overwrite_target = Path(directory) / "runner-log-overwrite-target"
        overwrite_target.write_text("must remain unchanged\n", encoding="utf-8")
        (overwrite_root / f"{first_gate}.stdout.log").symlink_to(overwrite_target)
        overwrite_result = subprocess.run(
            [
                sys.executable,
                str(LOCAL_RUNNER),
                "--workspace",
                str(workspace),
                "--output",
                str(overwrite_root / "run.json"),
                "--release-manifest",
                str(manifest),
                "--invocation-id",
                "local-runner-overwrite-acceptance-100",
                "--gate",
                first_gate,
                "--subject",
                f"{first_gate}={first_attestation['subject']['path']}",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if overwrite_result.returncode == 0 or overwrite_target.read_text(encoding="utf-8") != "must remain unchanged\n":
            raise AssertionError("local release runner followed or overwrote an existing log")
        run_root = workspace / "local-run"
        run_root.mkdir()
        run_entries = []
        for gate_id, (attestation_relative, _digest, _executed_at) in gate_evidence.items():
            stdout = run_root / f"{gate_id}.stdout.log"
            stderr = run_root / f"{gate_id}.stderr.log"
            stdout.write_text(f"{gate_id} passed\n", encoding="utf-8")
            stderr.write_text("", encoding="utf-8")
            attestation_path = workspace / attestation_relative
            attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
            subject = workspace / attestation["subject"]["path"]
            run_entries.append(
                {
                    "gate_id": gate_id,
                    "command": GATES[gate_id][1],
                    "exit_code": 0,
                    "started_at": attestation["executed_at"],
                    "finished_at": attestation["executed_at"],
                    "stdout": {
                        "path": stdout.relative_to(workspace).as_posix(),
                        "sha256": hashlib.sha256(stdout.read_bytes()).hexdigest(),
                    },
                    "stderr": {
                        "path": stderr.relative_to(workspace).as_posix(),
                        "sha256": hashlib.sha256(stderr.read_bytes()).hexdigest(),
                    },
                    "subject": attestation["subject"],
                    "dependencies": [
                        {"path": relative, "sha256": digest}
                        for relative, _path, digest in _subject_dependencies(
                            gate_id, subject, workspace
                        )
                    ],
                }
            )
        run_manifest = run_root / "run.json"
        run_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "local-release-run",
                    "invocation_id": "local-producer-acceptance-100",
                    "candidate": candidate,
                    "environment": "local-automated acceptance",
                    "tool_versions": {"python": platform.python_version()},
                    "started_at": min(item["started_at"] for item in run_entries),
                    "finished_at": max(item["finished_at"] for item in run_entries),
                    "gates": run_entries,
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        run_manifest_hash = hashlib.sha256(run_manifest.read_bytes()).hexdigest()
        for gate_id, (attestation_relative, _digest, executed_at) in gate_evidence.items():
            attestation_path = workspace / attestation_relative
            attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
            attestation["source"].update(
                {
                    "run_manifest": run_manifest.relative_to(workspace).as_posix(),
                    "run_manifest_sha256": run_manifest_hash,
                }
            )
            attestation_path.write_text(
                json.dumps(attestation, sort_keys=True) + "\n", encoding="utf-8"
            )
            gate_evidence[gate_id] = (
                attestation_relative,
                hashlib.sha256(attestation_path.read_bytes()).hexdigest(),
                executed_at,
            )

        original_run_manifest = run_manifest.read_bytes()
        first_attestation_path = workspace / gate_evidence[first_gate][0]
        original_first_attestation = first_attestation_path.read_bytes()
        mismatched_run = json.loads(original_run_manifest)
        mismatched_run["candidate"] = {
            **candidate,
            "build_digest": "c" * 64,
        }
        run_manifest.write_text(
            json.dumps(mismatched_run, sort_keys=True) + "\n", encoding="utf-8"
        )
        mismatched_attestation = json.loads(original_first_attestation)
        mismatched_attestation["source"]["run_manifest_sha256"] = hashlib.sha256(
            run_manifest.read_bytes()
        ).hexdigest()
        first_attestation_path.write_text(
            json.dumps(mismatched_attestation, sort_keys=True) + "\n", encoding="utf-8"
        )
        _run(
            _update_arguments(
                manifest,
                candidate,
                first_gate,
                gate_evidence[first_gate][0],
                hashlib.sha256(first_attestation_path.read_bytes()).hexdigest(),
                gate_evidence[first_gate][2],
            ),
            1,
        )
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("candidate-mismatched local run changed the manifest")
        run_manifest.write_bytes(original_run_manifest)
        first_attestation_path.write_bytes(original_first_attestation)

        _run(
            _update_arguments(
                manifest, candidate, first_gate, "evidence/minimal.json", minimal_hash
            ),
            1,
        )
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("minimal fake evidence changed the manifest")

        first_path, first_hash, first_executed = gate_evidence[first_gate]
        wrong_candidate = _update_arguments(
            manifest, candidate, first_gate, first_path, first_hash, first_executed
        )
        wrong_candidate[wrong_candidate.index("--source-revision") + 1] = "f" * 64
        _run(wrong_candidate, 1)
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("wrong-candidate rejection changed the manifest")

        outside = Path(directory) / "outside.json"
        outside.write_text('{"result":"outside"}\n', encoding="utf-8")
        traversal = _update_arguments(
            manifest,
            candidate,
            first_gate,
            "../outside.json",
            hashlib.sha256(outside.read_bytes()).hexdigest(),
        )
        _run(traversal, 1)
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("path-traversal rejection changed the manifest")

        first_attestation = workspace / gate_evidence[first_gate][0]
        original_first_attestation = first_attestation.read_bytes()
        for invalid_source in (
            {
                "kind": "local-automated",
                "invocation_id": "",
                "run_manifest": run_manifest.relative_to(workspace).as_posix(),
                "run_manifest_sha256": run_manifest_hash,
                "evidence_artifact": f"{first_gate}-evidence",
            },
            {
                "producer_workflow": ".github/workflows/release-evidence.yml",
                "producer_run_id": 100,
                "evidence_workflow": ".github/workflows/acceptance.yml",
                "evidence_run_id": 99,
                "evidence_artifact": f"{first_gate}-evidence",
                "invocation_id": "local-producer-acceptance-100",
            },
        ):
            invalid_attestation = json.loads(original_first_attestation)
            invalid_attestation["source"] = invalid_source
            first_attestation.write_text(
                json.dumps(invalid_attestation, sort_keys=True) + "\n", encoding="utf-8"
            )
            _run(
                _update_arguments(
                    manifest,
                    candidate,
                    first_gate,
                    gate_evidence[first_gate][0],
                    hashlib.sha256(first_attestation.read_bytes()).hexdigest(),
                    gate_evidence[first_gate][2],
                ),
                1,
            )
            if manifest.read_bytes() != initial_bytes:
                raise AssertionError("invalid local identity changed the manifest")
        first_attestation.write_bytes(original_first_attestation)

        for retired_gate in ("G10", "G12"):
            retired = _update_arguments(
                manifest, candidate, retired_gate, first_path, first_hash, first_executed
            )
            _run(retired, 2)
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("retired gate rejection changed the manifest")

        model_subject = workspace / "evidence" / "G09" / "subject" / "report.json"
        model_attestation_path = workspace / "evidence" / "G09" / "attestation.json"
        original_model_subject = model_subject.read_bytes()
        original_model_attestation = model_attestation_path.read_bytes()
        failed_model_report = json.loads(original_model_subject)
        failed_model_report["automated_pass"] = False
        model_subject.write_text(json.dumps(failed_model_report) + "\n", encoding="utf-8")
        model_attestation = json.loads(original_model_attestation)
        model_attestation["subject"]["sha256"] = hashlib.sha256(
            model_subject.read_bytes()
        ).hexdigest()
        model_attestation_path.write_text(
            json.dumps(model_attestation, sort_keys=True) + "\n", encoding="utf-8"
        )
        _run(
            _update_arguments(
                manifest,
                candidate,
                "G09",
                model_attestation_path.relative_to(workspace).as_posix(),
                hashlib.sha256(model_attestation_path.read_bytes()).hexdigest(),
                gate_evidence["G09"][2],
            ),
            1,
        )
        if manifest.read_bytes() != initial_bytes:
            raise AssertionError("failed automatic model rubric changed the manifest")
        model_subject.write_bytes(original_model_subject)
        model_attestation_path.write_bytes(original_model_attestation)

        for gate_id, dependency_name, mutate in (
            (
                "G03",
                "postgres-17-sql-audit.json",
                lambda value: {**value, "postgres_version": "16"},
            ),
            (
                "G07",
                "summary.json",
                lambda value: {**value, "build_digest": "f" * 64},
            ),
        ):
            subject = workspace / "evidence" / gate_id / "subject" / "report.json"
            dependency = subject.parent / dependency_name
            attestation_path = workspace / "evidence" / gate_id / "attestation.json"
            original_subject = subject.read_bytes()
            original_dependency = dependency.read_bytes()
            original_attestation = attestation_path.read_bytes()
            dependency.write_text(
                json.dumps(mutate(json.loads(original_dependency))) + "\n", encoding="utf-8"
            )
            decision = json.loads(original_subject)
            declaration = next(
                item for item in decision["evidence"] if item["path"] == dependency_name
            )
            declaration["sha256"] = hashlib.sha256(dependency.read_bytes()).hexdigest()
            subject.write_text(json.dumps(decision) + "\n", encoding="utf-8")
            attestation = json.loads(original_attestation)
            attestation["subject"]["sha256"] = hashlib.sha256(subject.read_bytes()).hexdigest()
            attestation_path.write_text(json.dumps(attestation, sort_keys=True) + "\n", encoding="utf-8")
            _run(
                _update_arguments(
                    manifest,
                    candidate,
                    gate_id,
                    attestation_path.relative_to(workspace).as_posix(),
                    hashlib.sha256(attestation_path.read_bytes()).hexdigest(),
                    gate_evidence[gate_id][2],
                ),
                1,
            )
            if manifest.read_bytes() != initial_bytes:
                raise AssertionError(f"{gate_id} semantic rejection changed the manifest")
            subject.write_bytes(original_subject)
            dependency.write_bytes(original_dependency)
            attestation_path.write_bytes(original_attestation)

        gate_ids = [gate["gate_id"] for gate in value["gates"]]
        concurrent = []
        for gate_id in gate_ids[:2]:
            concurrent.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(PRODUCER),
                        *_update_arguments(manifest, candidate, gate_id, *gate_evidence[gate_id]),
                    ],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for gate_id, process in zip(gate_ids[:2], concurrent, strict=True):
            stdout, stderr = process.communicate(timeout=15)
            if process.returncode != 0:
                raise AssertionError(
                    f"concurrent update failed for {gate_id}: {stdout}{stderr}"
                )
        concurrent_value = json.loads(manifest.read_text(encoding="utf-8"))
        concurrent_status = {
            gate["gate_id"]: gate["status"] for gate in concurrent_value["gates"]
        }
        if any(concurrent_status[gate_id] != "passed" for gate_id in gate_ids[:2]):
            raise AssertionError("concurrent updates lost a gate result")

        for gate_id in gate_ids[2:]:
            _run(
                _update_arguments(manifest, candidate, gate_id, *gate_evidence[gate_id]),
                0,
            )
        completed = manifest.read_bytes()
        _run(
            _update_arguments(manifest, candidate, first_gate, *gate_evidence[first_gate]),
            1,
        )
        if manifest.read_bytes() != completed:
            raise AssertionError("passed-gate overwrite rejection changed the manifest")

        package = Path(directory) / "release-evidence"
        package_arguments = [
            "package", str(manifest), str(package),
            "--release-image-descriptor", str(image_descriptor),
        ]
        packaged = json.loads(_run(package_arguments, 0).stdout)
        if packaged["gate_count"] != 19 or packaged["evidence_files"] != 161:
            raise AssertionError(f"package summary is incomplete: {packaged}")
        _run(["verify-package", str(package)], 0)
        packaged_run_log = package / "local-run" / f"{first_gate}.stdout.log"
        packaged_run_log_bytes = packaged_run_log.read_bytes()
        packaged_run_log.write_text("tampered local run log\n", encoding="utf-8")
        _run(["verify-package", str(package)], 1)
        packaged_run_log.write_bytes(packaged_run_log_bytes)
        workflow_image_descriptor = workspace / "release-image-workflow.json"
        workflow_image_value = json.loads(image_descriptor.read_text(encoding="utf-8"))
        workflow_image_value.pop("producer_kind")
        workflow_image_value.pop("invocation_id")
        workflow_image_value.pop("build_manifest")
        workflow_image_value.pop("build_manifest_sha256")
        workflow_image_value.update(
            {
                "producer_workflow": ".github/workflows/acceptance.yml",
                "producer_run_id": 100,
            }
        )
        workflow_image_descriptor.write_text(
            json.dumps(workflow_image_value, sort_keys=True) + "\n", encoding="utf-8"
        )
        _run(
            [
                "package",
                str(manifest),
                str(Path(directory) / "mixed-provenance-package"),
                "--release-image-descriptor",
                str(workflow_image_descriptor),
            ],
            1,
        )
        packaged_dependency = (
            package
            / "evidence"
            / "G11a"
            / "subject"
            / "raw"
            / "initial-deterministic-1.json"
        )
        packaged_dependency_bytes = packaged_dependency.read_bytes()
        packaged_dependency.unlink()
        _run(["verify-package", str(package)], 1)
        packaged_dependency.write_bytes(packaged_dependency_bytes)
        extra = package / "undeclared.txt"
        extra.write_text("not declared\n", encoding="utf-8")
        _run(["verify-package", str(package)], 1)
        extra.unlink()
        packaged_dependency.write_text('{"changed":true}\n', encoding="utf-8")
        _run(["verify-package", str(package)], 1)
        packaged_dependency.write_bytes(packaged_dependency_bytes)
        packaged_archive = package / "candidate-image" / "image.tar.gz"
        packaged_archive_bytes = packaged_archive.read_bytes()
        packaged_archive.write_bytes(b"changed image archive\n")
        _run(["verify-package", str(package)], 1)
        packaged_archive.write_bytes(packaged_archive_bytes)
        _run(["verify-package", str(package)], 0)
        aggregated = subprocess.run(
            [sys.executable, str(AGGREGATOR), str(package / "release-status.json")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if aggregated.returncode != 0 or json.loads(aggregated.stdout)["status"] != "passed":
            raise AssertionError("packaged manifest is not independently releasable")

        automatic_workspace = Path(directory) / "automatic-workspace"
        automatic_workspace.mkdir()
        automatic_manifest = automatic_workspace / "release-status.json"
        initialized = subprocess.run(
            [sys.executable, str(INITIALIZER), str(automatic_manifest)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if initialized.returncode != 0:
            raise AssertionError(initialized.stdout + initialized.stderr)
        repository_root = Path(directory) / "repository-artifacts"
        runtime_root = Path(directory) / "runtime-artifacts"
        repository_artifacts = {
            "G01": "repository-gate-evidence",
            "G02": "playwright-evidence",
            "G03": "postgres-matrix-evidence",
            "G04": "repository-gate-evidence",
            "G05": "compose-evidence",
            "G06": "backup-restore-evidence",
            "G07": "supply-chain-evidence",
            "G08": "repository-gate-evidence",
        }
        for gate_id, artifact in repository_artifacts.items():
            target = repository_root / artifact / gate_id
            shutil.copytree(workspace / "evidence" / gate_id / "subject", target)
        symlink_workspace = Path(directory) / "symlink-workspace"
        symlink_workspace.mkdir()
        symlink_manifest = symlink_workspace / "release-status.json"
        symlink_initialized = subprocess.run(
            [sys.executable, str(INITIALIZER), str(symlink_manifest)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if symlink_initialized.returncode != 0:
            raise AssertionError(symlink_initialized.stdout + symlink_initialized.stderr)
        g01_source = repository_root / repository_artifacts["G01"] / "G01"
        g01_report_path = g01_source / "report.json"
        original_g01_report = g01_report_path.read_bytes()
        g01_report = json.loads(original_g01_report)
        original_dependency_name = g01_report["evidence"][0]["path"]
        outside_dependency_root = Path(directory) / "outside-repository-evidence"
        outside_dependency_root.mkdir()
        shutil.copyfile(
            g01_source / original_dependency_name,
            outside_dependency_root / original_dependency_name,
        )
        (g01_source / "linked").symlink_to(outside_dependency_root, target_is_directory=True)
        g01_report["evidence"][0]["path"] = f"linked/{original_dependency_name}"
        g01_report_path.write_text(json.dumps(g01_report) + "\n", encoding="utf-8")
        symlink_assembly = subprocess.run(
            [
                sys.executable,
                str(ASSEMBLER),
                "--workspace",
                str(symlink_workspace),
                "--repository-evidence",
                str(repository_root),
                "--runtime-evidence",
                str(runtime_root),
                "--release-image-descriptor",
                str(workflow_image_descriptor),
                "--output",
                str(Path(directory) / "symlink-package"),
                "--candidate-ref",
                str(candidate["source_revision"]),
                "--repository-run-id",
                "99",
                "--runtime-run-id",
                "98",
                "--producer-run-id",
                "100",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if symlink_assembly.returncode == 0:
            raise AssertionError("assembler accepted an intermediate dependency symlink")
        (g01_source / "linked").unlink()
        g01_report_path.write_bytes(original_g01_report)
        model_root = runtime_root / "model-rubric-evidence"
        model_root.mkdir(parents=True)
        shutil.copyfile(
            workspace / "evidence" / "G09" / "subject" / "report.json",
            model_root / "report.json",
        )
        performance_root = runtime_root / "performance-evidence"
        (performance_root / "raw").mkdir(parents=True)
        for gate_id, scenario in {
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
        }.items():
            source_root = workspace / "evidence" / gate_id / "subject"
            shutil.copyfile(source_root / "report.json", performance_root / f"{scenario}.json")
            for raw in (source_root / "raw").iterdir():
                shutil.copyfile(raw, performance_root / "raw" / raw.name)
        automatic_package = Path(directory) / "automatic-package"
        assembled = subprocess.run(
            [
                sys.executable,
                str(ASSEMBLER),
                "--workspace",
                str(automatic_workspace),
                "--repository-evidence",
                str(repository_root),
                "--runtime-evidence",
                str(runtime_root),
                "--release-image-descriptor",
                str(workflow_image_descriptor),
                "--output",
                str(automatic_package),
                "--candidate-ref",
                str(candidate["source_revision"]),
                "--repository-run-id",
                "99",
                "--runtime-run-id",
                "98",
                "--producer-run-id",
                "100",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if assembled.returncode != 0:
            raise AssertionError(assembled.stdout + assembled.stderr)
        _run(["verify-package", str(automatic_package)], 0)

        performance_dependency = (
            workspace
            / "evidence"
            / "G11a"
            / "subject"
            / "raw"
            / "initial-deterministic-1.json"
        )
        original_dependency = performance_dependency.read_bytes()
        performance_dependency.write_text('{"tampered":true}\n', encoding="utf-8")
        _run(
            [
                "package", str(manifest), str(Path(directory) / "tampered-dependency"),
                "--release-image-descriptor", str(image_descriptor),
            ],
            1,
        )
        performance_dependency.write_bytes(original_dependency)

        first_subject = workspace / "evidence" / first_gate / "subject" / "report.json"
        first_subject.write_text('{"result":"tampered"}\n', encoding="utf-8")
        _run(
            [
                "package", str(manifest), str(Path(directory) / "tampered-package"),
                "--release-image-descriptor", str(image_descriptor),
            ],
            1,
        )

    print(
        json.dumps(
            {
                "atomic_update": True,
                "automatic_assembly": True,
                "candidate_mismatch_refused": True,
                "concurrent_updates_preserved": True,
                "downgrade_refused": True,
                "gate_count": 19,
                "minimal_fake_refused": True,
                "repository_semantic_fakes_refused": True,
                "package_verified": True,
                "path_escape_refused": True,
                "retired_gates_refused": True,
                "failed_model_rubric_refused": True,
                "tamper_refused": True,
                "transitive_evidence_packaged": True,
                "bundle_delete_add_change_refused": True,
                "image_archive_tamper_refused": True,
                "image_build_provenance_packaged": True,
                "intermediate_dependency_symlink_refused": True,
                "local_candidate_mismatch_refused": True,
                "local_log_overwrite_refused": True,
                "local_run_tamper_refused": True,
                "local_runner_executed": True,
                "performance_dependency_tamper_refused": True,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
