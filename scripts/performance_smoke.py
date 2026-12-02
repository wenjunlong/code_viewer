from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _percentile(samples: list[float], percentile: float) -> float:
    ordered = sorted(samples)
    rank = max(1, math.ceil(len(ordered) * percentile))
    return ordered[rank - 1]


def _result(
    *,
    mode: str,
    samples: list[float],
    statuses: list[int],
    concurrency: int,
    rounds: int,
    requests_per_round: int,
    threshold_seconds: float,
    threshold_p99_seconds: float | None = None,
    threshold_max_seconds: float | None = None,
    maximum_error_rate: float = 0,
    response_sizes: list[int] | None = None,
    maximum_response_bytes: int | None = None,
) -> dict[str, Any]:
    errors = sum(not 200 <= status < 300 for status in statuses)
    p50_ms = _percentile(samples, 0.50) * 1000
    p95_ms = _percentile(samples, 0.95) * 1000
    p99_ms = _percentile(samples, 0.99) * 1000
    max_ms = max(samples) * 1000
    error_rate = errors / len(statuses)
    passed = p95_ms < threshold_seconds * 1000 and error_rate <= maximum_error_rate
    if threshold_p99_seconds is not None:
        passed = passed and p99_ms < threshold_p99_seconds * 1000
    if threshold_max_seconds is not None:
        passed = passed and max_ms < threshold_max_seconds * 1000
    if maximum_response_bytes is not None and response_sizes:
        passed = passed and max(response_sizes) <= maximum_response_bytes
    result = {
        "mode": mode,
        "rounds": rounds,
        "requests_per_round": requests_per_round,
        "requests": len(samples),
        "concurrency": concurrency,
        "p50_ms": round(p50_ms, 2),
        "p95_ms": round(p95_ms, 2),
        "p99_ms": round(p99_ms, 2),
        "max_ms": round(max_ms, 2),
        "errors": errors,
        "error_rate": round(error_rate, 6),
        "threshold_p95_ms": round(threshold_seconds * 1000, 2),
        "maximum_error_rate": maximum_error_rate,
        "status": "passed" if passed else "failed",
    }
    if threshold_p99_seconds is not None:
        result["threshold_p99_ms"] = round(threshold_p99_seconds * 1000, 2)
    if threshold_max_seconds is not None:
        result["threshold_max_ms"] = round(threshold_max_seconds * 1000, 2)
    if response_sizes:
        result["response_bytes_max"] = max(response_sizes)
        result["response_bytes_p95"] = _percentile(
            [float(size) for size in response_sizes], 0.95
        )
    if maximum_response_bytes is not None:
        result["threshold_response_bytes_max"] = maximum_response_bytes
    return result


async def _measure_rounds(
    fetch: Callable[[], Awaitable[tuple[float, int]]],
    *,
    rounds: int,
    requests_per_round: int,
) -> tuple[list[float], list[int]]:
    samples: list[float] = []
    statuses: list[int] = []
    for _ in range(rounds):
        results = await asyncio.gather(*(fetch() for _ in range(requests_per_round)))
        samples.extend(duration for duration, _status in results)
        statuses.extend(status for _duration, status in results)
    return samples, statuses


def _run_git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


def _fixture_capture() -> object:
    from a_system.database_capture import MetadataCapture

    return MetadataCapture(
        database_version="17.0",
        status="complete",
        scopes=[
            {
                "schema": "business",
                "visible": True,
                "complete": True,
                "counts": {"tables": 1, "views": 0, "objects": 1},
                "failure_reason": None,
            }
        ],
        objects=[
            {
                "kind": "table",
                "schema": "business",
                "name": "refund",
                "qualified_name": "business.refund",
                "definition_status": "complete",
                "columns": [
                    {"name": "id", "type": "BIGINT", "nullable": False},
                    {"name": "request_no", "type": "TEXT", "nullable": False},
                    {"name": "status", "type": "TEXT", "nullable": False},
                ],
                "primary_key": {"name": "refund_pkey", "constrained_columns": ["id"]},
                "foreign_keys": [],
                "unique_constraints": [
                    {"name": "refund_request_no_uk", "column_names": ["request_no"]}
                ],
                "check_constraints": [],
                "indexes": [],
            }
        ],
        limitations=[],
    )


def _prepare_in_process_environment(workspace: Path) -> Path:
    repository = workspace / "refund-service"
    shutil.copytree(REPOSITORY_ROOT / "fixtures" / "java-spring-mybatis", repository)
    _run_git(repository, "init", "-b", "main")
    _run_git(repository, "config", "user.name", "A System Performance")
    _run_git(repository, "config", "user.email", "performance@example.invalid")
    _run_git(repository, "add", ".")
    _run_git(repository, "commit", "-m", "performance fixture")
    os.environ.update(
        {
            "A_SYSTEM_ENVIRONMENT": "testing",
            "A_SYSTEM_DATABASE_URL": f"sqlite:///{workspace / 'performance.sqlite3'}",
            "A_SYSTEM_ARTIFACT_ROOT": str(workspace / "artifacts"),
            "A_SYSTEM_ALLOWED_REPOSITORY_ROOTS": json.dumps([str(workspace)]),
            "A_SYSTEM_AUTH_MODE": "dev",
            "A_SYSTEM_AUTO_CREATE_SCHEMA": "true",
        }
    )
    return repository


def _publish_fixture(client: Any, repository: Path) -> tuple[str, dict[str, str]]:
    from a_system import worker

    project_response = client.post(
        "/api/v1/projects",
        json={"slug": "performance-fixture", "name": "Performance Fixture"},
    )
    project_response.raise_for_status()
    project_id = project_response.json()["id"]
    repository_response = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "refund-service", "local_path": str(repository)},
    )
    repository_response.raise_for_status()
    connection_response = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "fixture.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "PERFORMANCE_FIXTURE_DB",
            "allowed_schemas": ["business"],
        },
    )
    connection_response.raise_for_status()
    binding_response = client.patch(
        f"/api/v1/projects/{project_id}/repositories/{repository_response.json()['id']}",
        headers={"If-Match": '"1"'},
        json={"database_connection_id": connection_response.json()["id"]},
    )
    binding_response.raise_for_status()
    worker.capture_postgresql_metadata = lambda *_args: _fixture_capture()
    analysis_response = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "performance-baseline"},
        json={"reason": "in-process performance acceptance"},
    )
    analysis_response.raise_for_status()
    if not worker.run_once(worker_id="performance-worker"):
        raise RuntimeError("worker did not claim the performance fixture job")
    job_response = client.get(f"/api/v1/jobs/{analysis_response.json()['id']}")
    job_response.raise_for_status()
    if job_response.json()["status"] != "succeeded":
        raise RuntimeError(f"performance fixture publication failed: {job_response.text}")
    overview_response = client.get(f"/api/v1/projects/{project_id}/overview")
    overview_response.raise_for_status()
    sequence = overview_response.json()["publication_sequence"]
    return f"/api/v1/projects/{project_id}/overview", {
        "X-Publication-Sequence": str(sequence)
    }


async def _benchmark_asgi(
    app: object,
    path: str,
    headers: dict[str, str],
    *,
    concurrency: int,
    rounds: int,
    requests_per_round: int,
) -> tuple[list[float], list[int]]:
    import httpx

    semaphore = asyncio.Semaphore(concurrency)
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://asgi.local") as client:
        warmup = await client.get(path, headers=headers)
        warmup.raise_for_status()

        async def fetch() -> tuple[float, int]:
            async with semaphore:
                started = time.perf_counter()
                response = await client.get(path, headers=headers)
                return time.perf_counter() - started, response.status_code

        return await _measure_rounds(
            fetch,
            rounds=rounds,
            requests_per_round=requests_per_round,
        )


def _run_in_process(
    *, concurrency: int, rounds: int, requests_per_round: int, threshold_seconds: float
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="a_system_performance_") as temporary_directory:
        workspace = Path(temporary_directory)
        repository = _prepare_in_process_environment(workspace)
        try:
            from a_system.main import app
            from fastapi.testclient import TestClient

            with TestClient(app) as test_client:
                path, headers = _publish_fixture(test_client, repository)
                samples, statuses = asyncio.run(
                    _benchmark_asgi(
                        app,
                        path,
                        headers,
                        concurrency=concurrency,
                        rounds=rounds,
                        requests_per_round=requests_per_round,
                    )
                )
        finally:
            from a_system.database import engine

            engine.dispose()
    return _result(
        mode="in_process_asgi",
        samples=samples,
        statuses=statuses,
        concurrency=concurrency,
        rounds=rounds,
        requests_per_round=requests_per_round,
        threshold_seconds=threshold_seconds,
    )


def _read_secret_header(variable: str) -> str | None:
    file_name = os.environ.get(f"{variable}_FILE")
    if file_name:
        value = Path(file_name).read_text(encoding="utf-8").strip()
        return value or None
    value = os.environ.get(variable)
    return value.strip() if value and value.strip() else None


def _external_headers(sequence: int) -> dict[str, str]:
    headers = {"X-Publication-Sequence": str(sequence)}
    cookie = _read_secret_header("A_SYSTEM_PERFORMANCE_COOKIE")
    authorization = _read_secret_header("A_SYSTEM_PERFORMANCE_AUTHORIZATION")
    if cookie:
        headers["Cookie"] = cookie
    if authorization:
        headers["Authorization"] = authorization
    return headers


def _fetch_external(
    base_url: str,
    path: str,
    headers: dict[str, str],
    timeout_seconds: float,
) -> tuple[float, int, int]:
    request = urllib.request.Request(f"{base_url}{path}", headers=headers)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            content = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        content = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError):
        content = b""
        status = 0
    return time.perf_counter() - started, status, len(content)


def _benchmark_external_paths(
    *,
    base_url: str,
    paths: list[str],
    headers: dict[str, str],
    concurrency: int,
    rounds: int,
    requests_per_round: int,
    timeout_seconds: float,
) -> tuple[list[float], list[int], list[int]]:
    samples: list[float] = []
    statuses: list[int] = []
    sizes: list[int] = []
    for path in paths:
        _fetch_external(base_url, path, headers, timeout_seconds)
    for _ in range(rounds):
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [
                pool.submit(
                    _fetch_external,
                    base_url,
                    paths[index % len(paths)],
                    headers,
                    timeout_seconds,
                )
                for index in range(requests_per_round)
            ]
            for future in as_completed(futures):
                duration, status, size = future.result()
                samples.append(duration)
                statuses.append(status)
                sizes.append(size)
    return samples, statuses, sizes


def _load_generator_hardware() -> dict[str, Any]:
    memory_bytes = None
    try:
        memory_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        pass
    disk = shutil.disk_usage(Path.cwd())
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "memory_bytes": memory_bytes,
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
    }


def _load_json_file(variable: str) -> dict[str, Any] | None:
    file_name = os.environ.get(variable)
    if not file_name:
        return None
    value = json.loads(Path(file_name).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError(f"{variable} must contain a JSON object")
    return value


def _hardware_gate(metadata: dict[str, Any] | None) -> dict[str, Any]:
    requirements = {"cpu_count_min": 8, "memory_gib_min": 16, "disk_type": "SSD"}
    if metadata is None:
        return {"status": "not_measured", "requirements": requirements}
    cpu_count = metadata.get("cpu_count")
    memory_gib = metadata.get("memory_gib")
    disk_type = str(metadata.get("disk_type", ""))
    topology = metadata.get("topology")
    complete = (
        isinstance(cpu_count, (int, float))
        and isinstance(memory_gib, (int, float))
        and bool(disk_type)
        and bool(topology)
    )
    passed = (
        complete
        and cpu_count >= 8
        and memory_gib >= 16
        and "ssd" in disk_type.casefold()
    )
    return {
        "status": "passed" if passed else "failed" if complete else "not_measured",
        "requirements": requirements,
        "declared": metadata,
    }


def _publication_metric(observability: dict[str, Any] | None) -> dict[str, Any]:
    if observability is None:
        return {
            "status": "not_measured",
            "threshold_p95_ms": 3000,
            "threshold_max_ms": 10000,
            "minimum_samples": 5,
        }
    samples_ms = observability.get("samples_ms")
    if not isinstance(samples_ms, list) or not all(
        isinstance(value, (int, float)) and value >= 0 for value in samples_ms
    ):
        raise ValueError("publication observability requires a non-negative samples_ms array")
    if not samples_ms:
        return {
            "status": "not_measured",
            "threshold_p95_ms": 3000,
            "threshold_max_ms": 10000,
            "minimum_samples": 5,
            "source": observability.get("source"),
        }
    errors = int(observability.get("errors", 0))
    total = int(observability.get("total", len(samples_ms)))
    if errors < 0 or total != len(samples_ms) or errors > total:
        raise ValueError("publication observability errors/total are inconsistent")
    statuses = [200] * (total - errors) + [500] * errors
    result = _result(
        mode="external_observability",
        samples=[float(value) / 1000 for value in samples_ms],
        statuses=statuses,
        concurrency=1,
        rounds=len(samples_ms),
        requests_per_round=1,
        threshold_seconds=3,
        threshold_max_seconds=10,
        maximum_error_rate=0,
    )
    result["minimum_samples"] = 5
    result["source"] = observability.get("source")
    result["window"] = observability.get("window")
    if len(samples_ms) < 5:
        result["status"] = "not_measured"
    return result


def _run_external_acceptance(
    *,
    base_url: str,
    project_id: int,
    sequence: int,
    evidence_id: int,
    concurrency: int,
    rounds: int,
    requests_per_round: int,
    timeout_seconds: float,
    target_hardware: dict[str, Any] | None,
    publication_observability: dict[str, Any] | None,
) -> dict[str, Any]:
    headers = _external_headers(sequence)
    page_paths = [
        f"/api/v1/projects/{project_id}/overview",
        f"/api/v1/projects/{project_id}/data-objects?limit=200",
        f"/api/v1/projects/{project_id}/flows?limit=200",
        f"/api/v1/projects/{project_id}/changes",
    ]
    page_samples, page_statuses, page_sizes = _benchmark_external_paths(
        base_url=base_url,
        paths=page_paths,
        headers=headers,
        concurrency=concurrency,
        rounds=rounds,
        requests_per_round=requests_per_round,
        timeout_seconds=timeout_seconds,
    )
    evidence_samples, evidence_statuses, evidence_sizes = _benchmark_external_paths(
        base_url=base_url,
        paths=[f"/api/v1/projects/{project_id}/evidence/{evidence_id}"],
        headers=headers,
        concurrency=concurrency,
        rounds=rounds,
        requests_per_round=requests_per_round,
        timeout_seconds=timeout_seconds,
    )
    metrics = {
        "published_pages": _result(
            mode="external_http",
            samples=page_samples,
            statuses=page_statuses,
            response_sizes=page_sizes,
            concurrency=concurrency,
            rounds=rounds,
            requests_per_round=requests_per_round,
            threshold_seconds=0.4,
            threshold_p99_seconds=1,
            maximum_error_rate=0.001,
        ),
        "evidence": _result(
            mode="external_http",
            samples=evidence_samples,
            statuses=evidence_statuses,
            response_sizes=evidence_sizes,
            concurrency=concurrency,
            rounds=rounds,
            requests_per_round=requests_per_round,
            threshold_seconds=0.5,
            maximum_error_rate=0,
            maximum_response_bytes=200_000,
        ),
        "publication": _publication_metric(publication_observability),
    }
    hardware = _hardware_gate(target_hardware)
    measured_statuses = [metric["status"] for metric in metrics.values()] + [hardware["status"]]
    if "failed" in measured_statuses:
        status = "failed"
    elif "not_measured" in measured_statuses:
        status = "incomplete"
    else:
        status = "passed"
    limitations = []
    if hardware["status"] == "not_measured":
        limitations.append("Target hardware metadata was not supplied or was incomplete.")
    if metrics["publication"]["status"] == "not_measured":
        limitations.append("At least five publication transaction samples were not supplied.")
    limitations.append(
        "This scoped command does not measure first analysis, model generation, incremental "
        "analysis, worker takeover, retained storage, or reads during a concurrent analysis."
    )
    return {
        "schema_version": 1,
        "mode": "external_production",
        "status": status,
        "measured_at": datetime.now(UTC).isoformat(),
        "target": {
            "base_url": base_url,
            "project_id": project_id,
            "publication_sequence": sequence,
            "evidence_id": evidence_id,
        },
        "acceptance_scope": ["published_pages", "evidence", "publication_transaction"],
        "unmeasured_requirements": [
            "first_deterministic_analysis",
            "core_model_generation",
            "small_source_update",
            "single_constraint_update",
            "worker_takeover",
            "reads_during_background_analysis",
            "retained_publication_storage",
        ],
        "hardware": {
            "load_generator": _load_generator_hardware(),
            "target": hardware,
        },
        "workload": {
            "rounds": rounds,
            "requests_per_round": requests_per_round,
            "concurrency": concurrency,
            "page_paths": page_paths,
        },
        "metrics": metrics,
        "limitations": limitations,
    }


def _write_report(report: dict[str, Any]) -> None:
    output = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True)
    report_path = os.environ.get("A_SYSTEM_PERFORMANCE_REPORT")
    if report_path:
        Path(report_path).write_text(f"{output}\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))


def _run_external_from_environment(
    *,
    concurrency: int,
    rounds: int,
    requests_per_round: int,
) -> int:
    base_url = os.environ.get("A_SYSTEM_PERFORMANCE_BASE_URL", "").rstrip("/")
    if not base_url:
        report = {
            "schema_version": 1,
            "mode": "external_production",
            "status": "incomplete",
            "measured_at": datetime.now(UTC).isoformat(),
            "metrics": {},
            "limitations": [
                "External deployment is unavailable: set A_SYSTEM_PERFORMANCE_BASE_URL."
            ],
        }
        _write_report(report)
        return 3
    required = {
        "project_id": os.environ.get("A_SYSTEM_PERFORMANCE_PROJECT_ID"),
        "publication_sequence": os.environ.get("A_SYSTEM_PERFORMANCE_PUBLICATION_SEQUENCE"),
        "evidence_id": os.environ.get("A_SYSTEM_PERFORMANCE_EVIDENCE_ID"),
    }
    if any(value is None for value in required.values()):
        print(
            "External performance requires project, publication sequence, and evidence ID.",
            file=sys.stderr,
        )
        return 2
    if rounds < 5:
        print("External acceptance requires at least five rounds.", file=sys.stderr)
        return 2
    try:
        project_id = int(required["project_id"] or "")
        sequence = int(required["publication_sequence"] or "")
        evidence_id = int(required["evidence_id"] or "")
        if min(project_id, sequence, evidence_id) < 1:
            raise ValueError
        target_hardware = _load_json_file("A_SYSTEM_PERFORMANCE_TARGET_METADATA_FILE")
        publication_observability = _load_json_file(
            "A_SYSTEM_PERFORMANCE_PUBLICATION_SAMPLES_FILE"
        )
        timeout_seconds = float(os.environ.get("A_SYSTEM_PERFORMANCE_TIMEOUT_SECONDS", "10"))
        if timeout_seconds <= 0:
            raise ValueError
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"Invalid external performance configuration: {exc}", file=sys.stderr)
        return 2

    try:
        report = _run_external_acceptance(
            base_url=base_url,
            project_id=project_id,
            sequence=sequence,
            evidence_id=evidence_id,
            concurrency=concurrency,
            rounds=rounds,
            requests_per_round=requests_per_round,
            timeout_seconds=timeout_seconds,
            target_hardware=target_hardware,
            publication_observability=publication_observability,
        )
    except OSError as exc:
        print(f"Invalid external performance credentials: {exc}", file=sys.stderr)
        return 2
    _write_report(report)
    if report["status"] == "passed":
        return 0
    if report["status"] == "failed":
        return 1
    return 3


def main() -> int:
    parser = argparse.ArgumentParser(description="Run A System performance acceptance")
    parser.add_argument(
        "--external",
        action="store_true",
        help="measure a configured external production deployment",
    )
    args = parser.parse_args()
    concurrency = int(os.environ.get("A_SYSTEM_PERFORMANCE_CONCURRENCY", "10"))
    rounds = int(os.environ.get("A_SYSTEM_PERFORMANCE_ROUNDS", "5"))
    requests_per_round = int(os.environ.get("A_SYSTEM_PERFORMANCE_REQUESTS", "50"))
    threshold_seconds = float(os.environ.get("A_SYSTEM_PERFORMANCE_P95_SECONDS", "0.4"))
    if min(concurrency, rounds, requests_per_round) < 1:
        print("Concurrency, rounds and requests must be positive integers.", file=sys.stderr)
        return 2
    if args.external:
        return _run_external_from_environment(
            concurrency=concurrency,
            rounds=rounds,
            requests_per_round=requests_per_round,
        )

    result = _run_in_process(
        concurrency=concurrency,
        rounds=rounds,
        requests_per_round=requests_per_round,
        threshold_seconds=threshold_seconds,
    )
    _write_report(result)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
