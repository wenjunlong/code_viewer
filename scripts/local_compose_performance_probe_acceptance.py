#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Self
from unittest.mock import patch

from local_compose_performance_probe import Probe

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts" / "local_compose_performance_probe.py"
DIGEST = "a" * 64
JOB_STATUSES: list[str] = []


class Response:
    def __init__(self, status: int, payload: dict[str, object] | None = None) -> None:
        self.status = status
        self.raw = json.dumps(payload).encode() if payload is not None else b""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.raw


def _urlopen(request: object, *, timeout: float) -> Response:
    if timeout != 30:
        raise AssertionError("probe did not use the production request timeout")
    cookie = request.get_header("Cookie")
    sequence = request.get_header("X-publication-sequence")
    if cookie == "a_session=real-session-token; a_csrf=real-csrf-token":
        if request.get_header("X-csrf-token") != "real-csrf-token":
            return Response(403)
        if request.full_url.endswith("/analyses"):
            return Response(202, {"id": 123, "status": "queued"})
    if cookie != "a_session=real-session-token":
        return Response(401)
    url = request.full_url
    if url.endswith("/jobs/123"):
        status = JOB_STATUSES.pop(0) if JOB_STATUSES else "succeeded"
        return Response(200, {"id": 123, "status": status})
    if sequence is None and url.endswith("/overview"):
        return Response(200, {"publication_sequence": 7, "data": {"measured": True}})
    if sequence != "7":
        return Response(409)
    if url.endswith("/evidence/19"):
        return Response(200, {"id": 19, "content": "measured evidence"})
    if url.endswith("/missing"):
        return Response(404)
    return Response(200, {"publication_sequence": 7, "data": {"measured": True}})


def _run(scenario: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PROBE), "--scenario", scenario],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a-system-local-probe-") as raw_root:
        root = Path(raw_root)
        compose_file = root / "compose.yaml"
        compose_file.write_text("services: {}\n", encoding="utf-8")
        token = root / "session-token"
        token.write_text("real-session-token\n", encoding="utf-8")
        csrf = root / "csrf-token"
        csrf.write_text("real-csrf-token\n", encoding="utf-8")
        metadata = root / "metadata.json"
        metadata.write_text(json.dumps({"build_digest": DIGEST}), encoding="utf-8")
        fake_docker = root / "docker"
        fake_docker.write_text(
            f"#!/bin/sh\n"
            f"if [ \"$1\" = inspect ]; then printf 'sha256:{DIGEST}\\n'; exit 0; fi\n"
            'case "$*" in\n'
            "  *'current_publication_id IS NOT NULL'*) printf '1\\n' ;;\n"
            "  *'repository.local_path'*) printf 'oldtree|newtree|/repositories/benchmark\\n' ;;\n"
            "  *'git -C /repositories/benchmark diff --name-only'*) printf 'src/A.java\\n' ;;\n"
            "  *'SELECT NOT EXISTS'*) printf 't\\n' ;;\n"
            "  *'old_facts AS'*) printf '1\\n' ;;\n"
            "  *'status ||'*) printf 'succeeded:2\\n' ;;\n"
            "  *'FROM core.model_run WHERE job_id = 123'*) printf '%s\\n' "
            '\'{"run_count":2,"input_tokens":100,"unmetered_runs":0,'
            '"provider_latency_seconds":2.5,"errors":0}\' ;;\n'
            "  *'from a_system.config import get_settings'*) printf '%s\\n' "
            '\'{"max_tasks":50,"max_input_tokens":1000000}\' ;;\n'
            "  *'WHERE job_id = 123'*) printf '1\\n' ;;\n"
            "  *'count(*) FROM meta.publication WHERE project_id'*) printf '20\\n' ;;\n"
            "  *'pg_database_size'*) printf '1000\\n' ;;\n"
            "  *'exec -T worker python -c'*) printf '2000\\n' ;;\n"
            "  *'ps -q web'*) printf 'web-container\\n' ;;\n"
            "  *'ps -q worker'*) printf 'worker-container\\n' ;;\n"
            "  *'ps -q postgres'*) printf 'postgres-container\\n' ;;\n"
            "  *'logs --no-color --since'*) printf '%s\\n' "
            '\'{"event":"publication_finished","job_id":123,'
            '"status":"succeeded","duration_ms":12.5}\' ;;\n'
            "  *'kill -s KILL worker'*) exit 0 ;;\n"
            "  *'up -d worker'*) exit 0 ;;\n"
            "  *) if [ \"$1\" = stats ]; then printf '25%%|100MiB / 16GiB\\n10%%|200MiB / 16GiB\\n5%%|300MiB / 16GiB\\n'; else exit 9; fi ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        fake_docker.chmod(0o755)

        config_value = {
            "compose_file": str(compose_file),
            "compose_project": "acceptance",
            "docker_bin": str(fake_docker),
            "base_url": "https://performance.example.invalid",
            "project_id": 3,
            "publication_sequence": 7,
            "session_token_file": str(token),
            "csrf_token_file": str(csrf),
            "page_paths": [
                "/api/v1/projects/3/overview",
                "/api/v1/projects/3/missing",
            ],
            "read_concurrency": 10,
            "page_request_count": 20,
            "evidence_id": 19,
            "evidence_request_count": 5,
            "artifact_root": "/var/lib/a-system/artifacts",
            "joern_cache_path": "/var/lib/a-system/joern-cache",
            "background_paths": ["/api/v1/projects/3/overview"],
            "background_request_count": 1000,
            "analysis_timeout_seconds": 2,
            "resource_sample_seconds": 0.01,
            "comparison_project_ids": {
                "small-update": [4],
                "constraint-update": [5],
            },
        }
        config = root / "config.json"
        config.write_text(json.dumps(config_value), encoding="utf-8")
        env = os.environ.copy()
        env.update(
            {
                "A_SYSTEM_LOCAL_PERFORMANCE_PROBE_CONFIG": str(config),
                "A_SYSTEM_PERFORMANCE_METADATA_FILE": str(metadata),
            }
        )
        probe = Probe(config_value, {"build_digest": DIGEST}, "page-read")
        probe.verify_candidate()
        with patch("urllib.request.urlopen", side_effect=_urlopen):
            page_result = probe.page_read()
            if (
                page_result["concurrency"] != 10
                or len(page_result["latencies_ms"]) != 20
            ):
                raise AssertionError(
                    "page probe did not collect the configured real requests"
                )
            if set(page_result["statuses"]) != {200, 404}:
                raise AssertionError("page probe hid a real HTTP failure status")

            evidence_result = probe.evidence_read()
            if evidence_result["statuses"] != [200] * 5:
                raise AssertionError(
                    "evidence probe did not read the configured evidence"
                )
            if min(evidence_result["response_bytes"]) <= 0:
                raise AssertionError("evidence probe did not measure response bytes")

            JOB_STATUSES[:] = ["running", "succeeded"]
            deterministic = probe.deterministic_analysis()
            if deterministic != {
                "cpu_peak_percent": 40.0,
                "memory_peak_bytes": 600 * 1024**2,
                "errors": 0,
            }:
                raise AssertionError(
                    "deterministic probe did not measure real resources"
                )

            JOB_STATUSES[:] = ["running", "succeeded"]
            model = probe.model_analysis()
            if model != {
                "within_budget": True,
                "provider_latency_seconds": 2.5,
                "errors": 0,
            }:
                raise AssertionError("model probe did not aggregate real ModelRun rows")

            JOB_STATUSES[:] = ["succeeded"]
            small = probe.update_analysis("small-update")
            if (
                small["changed_files"] != 1
                or not small["semantic_match"]
                or small["errors"] != 0
                or small["duration_seconds"] < 0
            ):
                raise AssertionError("small update did not compare real clean facts")

            JOB_STATUSES[:] = ["succeeded"]
            constraint = probe.update_analysis("constraint-update")
            if (
                constraint["changed_constraints"] != 1
                or not constraint["semantic_match"]
                or constraint["errors"] != 0
                or constraint["duration_seconds"] < 0
            ):
                raise AssertionError(
                    "constraint update did not compare real clean facts"
                )

            JOB_STATUSES[:] = ["succeeded"]
            publication = probe.publication()
            if publication != {"latencies_ms": [12.5], "rollback_count": 0}:
                raise AssertionError(
                    "publication probe did not use transaction timing logs"
                )

            JOB_STATUSES[:] = ["running", "succeeded"]
            background = probe.background_availability()
            if background["statuses"] != [200] * 1000 or any(
                background["response_version_mixes"]
            ):
                raise AssertionError("background probe did not bind published versions")

            JOB_STATUSES[:] = ["running"]
            takeover = probe.worker_takeover()
            if (
                takeover["duplicate_publications"] != 0
                or takeover["recovery_seconds"] < 0
            ):
                raise AssertionError(
                    "worker probe did not verify duplicate publications"
                )

        if probe.retained_capacity() != {
            "artifact_bytes": 2000,
            "database_bytes": 1000,
            "joern_cache_excluded": True,
            "publications": 20,
        }:
            raise AssertionError("capacity probe did not measure retained storage")

        changed = json.loads(metadata.read_text(encoding="utf-8"))
        changed["build_digest"] = "b" * 64
        metadata.write_text(json.dumps(changed), encoding="utf-8")
        mismatch = _run("page-read", env)
        if mismatch.returncode != 1 or "frozen candidate" not in mismatch.stderr:
            raise AssertionError("candidate mismatch was accepted")
    print("local_compose_performance_probe_acceptance_ok scenarios=12")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
