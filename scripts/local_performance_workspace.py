#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from performance_benchmark import generate as generate_benchmark
from performance_benchmark import verify as verify_benchmark

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = (
    "initial-deterministic",
    "small-update",
    "constraint-update",
    "page-read",
    "evidence-read",
    "publication",
    "worker-takeover",
    "background-availability",
    "retained-capacity",
)
PROJECT_SCENARIOS = (
    "initial-deterministic",
    "small-update",
    "constraint-update",
    "publication",
    "worker-takeover",
)
COMPARISON_SCENARIOS = ("small-update", "constraint-update")
MARKER = ".a-system-performance-workspace.json"
MODEL_TIMEOUT_SECONDS = 600
MODEL_MAX_TASKS = 10
MODEL_MAX_INPUT_TOKENS = 1_000_000


class WorkspaceError(RuntimeError):
    pass


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _model_configuration(base_url: str, model_name: str) -> dict[str, Any]:
    rubric = yaml.safe_load(
        (ROOT / "fixtures/expected/model-rubric.yaml").read_text(encoding="utf-8")
    )
    return {
        "provider_endpoint_sha256": _canonical_hash(base_url),
        "model": model_name,
        "temperature": 0,
        "timeout_seconds": MODEL_TIMEOUT_SECONDS,
        "max_tasks": MODEL_MAX_TASKS,
        "max_input_tokens": MODEL_MAX_INPUT_TOKENS,
        "max_retries": 2,
        "rubric_sha256": _canonical_hash(rubric),
    }


def _write_json(path: Path, value: Any) -> None:
    path.write_bytes(_json_bytes(value))


def _load(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"{description} is unavailable or invalid") from exc
    if not isinstance(value, dict):
        raise WorkspaceError(f"{description} must contain one JSON object")
    return value


def _digest(value: str, description: str, lengths: tuple[int, ...]) -> str:
    if len(value) not in lengths or re.fullmatch(r"[0-9a-f]+", value) is None:
        raise WorkspaceError(f"{description} must be a lowercase hexadecimal digest")
    return value


def _run(
    command: list[str],
    *,
    timeout: float = 3600,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"command is unavailable or timed out: {command[0]}") from exc
    if completed.returncode != 0:
        raise WorkspaceError(
            f"command failed ({' '.join(command[:4])}): {completed.stderr[-1000:].strip()}"
        )
    return completed.stdout.strip()


def _image_digest(image: str) -> str:
    value = _run(["docker", "image", "inspect", "--format", "{{.Id}}", image], timeout=60)
    match = re.fullmatch(r"sha256:([0-9a-f]{64})", value)
    if match is None:
        raise WorkspaceError("candidate image has no immutable SHA-256 image ID")
    return match.group(1)


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _secret(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)


def _git_environment() -> dict[str, str]:
    return os.environ | {
        "GIT_AUTHOR_NAME": "A System Performance",
        "GIT_AUTHOR_EMAIL": "performance@example.invalid",
        "GIT_COMMITTER_NAME": "A System Performance",
        "GIT_COMMITTER_EMAIL": "performance@example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }


def _git_init(path: Path) -> None:
    env = _git_environment()
    _run(["git", "init", "-b", "main"], cwd=path, env=env)
    _run(["git", "add", "."], cwd=path, env=env)
    _run(["git", "commit", "-m", "fixed performance benchmark"], cwd=path, env=env)


def _clone(source: Path, target: Path) -> None:
    _run(["git", "clone", "--quiet", str(source), str(target)], timeout=600)


def _apply_small_update(repository: Path, index: int) -> None:
    target = repository / f"src/main/java/benchmark/generated/Benchmark{index - 1:04d}.java"
    if not target.is_file():
        raise WorkspaceError(f"small-update target is missing: {target}")
    marker = f"    // measured small update {index}"
    payload = target.read_text(encoding="utf-8")
    if marker in payload:
        raise WorkspaceError(f"small update {index} was already applied")
    closing = payload.rfind("}\n")
    if closing < 0:
        raise WorkspaceError("small-update Java source has no closing brace")
    target.write_text(payload[:closing] + marker + "\n" + payload[closing:], encoding="utf-8")
    env = _git_environment()
    _run(["git", "add", target.name], cwd=target.parent, env=env)
    _run(["git", "commit", "-m", f"performance small update {index}"], cwd=repository, env=env)


def project_plan() -> dict[str, Any]:
    scenario = {name: [f"{name}-{index}" for index in range(1, 6)] for name in PROJECT_SCENARIOS}
    comparison = {
        name: [f"{name}-clean-{index}" for index in range(1, 6)]
        for name in COMPARISON_SCENARIOS
    }
    return {"main": "retained-main", "scenario": scenario, "comparison": comparison}


def _compose_document(
    *,
    workspace: Path,
    image_id: str,
    port: int,
    network_subnet: str,
    model_base_url: str = "https://model.performance.invalid/v1",
    model_name: str = "not-used-for-non-model-gates",
) -> dict[str, Any]:
    secret_root = workspace / "secrets"
    app_environment = {
        "A_SYSTEM_ENVIRONMENT": "production",
        "A_SYSTEM_DATABASE_URL_FILE": "/run/secrets/database_url",
        "A_SYSTEM_AUTO_CREATE_SCHEMA": "false",
        "A_SYSTEM_AUTH_MODE": "oidc",
        "A_SYSTEM_OIDC_ISSUER": "https://identity.performance.invalid",
        "A_SYSTEM_OIDC_CLIENT_ID": "a-system-performance",
        "A_SYSTEM_OIDC_REDIRECT_URI": "https://a-system.performance.invalid/auth/callback",
        "A_SYSTEM_OIDC_CLIENT_SECRET_FILE": "/run/secrets/oidc_client_secret",
        "A_SYSTEM_SESSION_SECRET_FILE": "/run/secrets/session_secret",
        "A_SYSTEM_OIDC_ADMIN_SUBJECTS": "performance-admin",
        "A_SYSTEM_MODEL_BASE_URL": model_base_url,
        "A_SYSTEM_MODEL_NAME": model_name,
        "A_SYSTEM_MODEL_API_KEY_FILE": "/run/secrets/model_api_key",
        "A_SYSTEM_MODEL_TIMEOUT_SECONDS": str(MODEL_TIMEOUT_SECONDS),
        "A_SYSTEM_MODEL_MAX_TASKS": str(MODEL_MAX_TASKS),
        "A_SYSTEM_MODEL_MAX_INPUT_TOKENS": str(MODEL_MAX_INPUT_TOKENS),
        "A_SYSTEM_ARTIFACT_ROOT": "/var/lib/a-system/artifacts",
        "A_SYSTEM_ALLOWED_REPOSITORY_ROOTS": '["/workspace"]',
        "A_SYSTEM_ALLOWED_DATABASE_NETWORKS": json.dumps([network_subnet]),
    }
    app_secrets = [
        "postgres_password",
        "database_url",
        "oidc_client_secret",
        "session_secret",
        "model_api_key",
    ]
    return {
        "services": {
            "postgres": {
                "image": "postgres:17.7-bookworm",
                "environment": {
                    "POSTGRES_DB": "a_system",
                    "POSTGRES_USER": "a_system",
                    "POSTGRES_PASSWORD_FILE": "/run/secrets/postgres_password",
                },
                "secrets": ["postgres_password"],
                "volumes": ["postgres-data:/var/lib/postgresql/data"],
                "healthcheck": {
                    "test": ["CMD-SHELL", "pg_isready -U a_system -d a_system"],
                    "interval": "2s",
                    "timeout": "3s",
                    "retries": 60,
                },
            },
            "migrate": {
                "image": image_id,
                "command": ["alembic", "upgrade", "head"],
                "environment": app_environment,
                "env_file": [str(secret_root / "database_credentials.env")],
                "secrets": app_secrets,
                "depends_on": {"postgres": {"condition": "service_healthy"}},
            },
            "web": {
                "image": image_id,
                "environment": app_environment,
                "env_file": [str(secret_root / "database_credentials.env")],
                "secrets": app_secrets,
                "volumes": [
                    "artifacts:/var/lib/a-system/artifacts",
                    f"{workspace}:/workspace:ro",
                ],
                "ports": [f"127.0.0.1:{port}:8000"],
                "init": True,
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python",
                        "-c",
                        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=2).read()",
                    ],
                    "interval": "2s",
                    "timeout": "3s",
                    "retries": 60,
                },
                "depends_on": {"migrate": {"condition": "service_completed_successfully"}},
            },
            "worker": {
                "image": image_id,
                "command": ["a-system-worker"],
                "environment": app_environment,
                "env_file": [str(secret_root / "database_credentials.env")],
                "secrets": app_secrets,
                "volumes": [
                    "artifacts:/var/lib/a-system/artifacts",
                    f"{workspace}:/workspace:ro",
                ],
                "init": True,
                "extra_hosts": ["host.docker.internal:host-gateway"],
                "depends_on": {"migrate": {"condition": "service_completed_successfully"}},
            },
        },
        "secrets": {
            name: {"file": str(secret_root / f"{name}.txt")}
            for name in app_secrets
        },
        "volumes": {"postgres-data": {}, "artifacts": {}},
        "networks": {
            "default": {"ipam": {"config": [{"subnet": network_subnet}]}}
        },
    }


@dataclass
class Api:
    base_url: str
    session_token: str
    csrf_token: str

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        headers = {"Cookie": f"a_session={self.session_token}; a_csrf={self.csrf_token}"}
        if payload is not None:
            headers.update({"Content-Type": "application/json", "X-CSRF-Token": self.csrf_token})
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if extra_headers:
            headers.update(extra_headers)
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except OSError as exc:
            raise WorkspaceError(f"API request failed: {method} {path}") from exc
        if status < 200 or status >= 300:
            raise WorkspaceError(
                f"API request returned {status}: {method} {path}: {raw[-500:].decode(errors='replace')}"
            )
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise WorkspaceError(f"API returned invalid JSON: {method} {path}") from exc
        if not isinstance(value, dict):
            raise WorkspaceError(f"API returned a non-object: {method} {path}")
        return value

    def create_project(self, slug: str, repository: str, database: str) -> int:
        project = self.request("POST", "/api/v1/projects", {"slug": slug, "name": slug})
        project_id = int(project["id"])
        connection = self.request(
            "POST",
            f"/api/v1/projects/{project_id}/database-connections",
            {
                "name": "benchmark",
                "host": "postgres",
                "port": 5432,
                "database_name": database,
                "environment": "performance",
                "credential_ref": "SCENARIO_DB",
                "allowed_schemas": ["benchmark"],
            },
        )
        self.request(
            "POST",
            f"/api/v1/projects/{project_id}/repositories",
            {
                "name": "benchmark",
                "local_path": repository,
                "include_globs": ["pom.xml", "src/main/java/**/*.java", "src/main/resources/**/*.xml"],
                "exclude_globs": [],
                "database_connection_id": int(connection["id"]),
            },
        )
        return project_id

    def set_retention(self, project_id: int, count: int) -> None:
        self.request(
            "PATCH",
            f"/api/v1/projects/{project_id}",
            {"retention_count": count},
            extra_headers={"If-Match": '"1"'},
        )

    def analyze(self, project_id: int, reason: str, timeout: float = 2100) -> dict[str, Any]:
        job = self.start_analysis(project_id, reason)
        return self.wait_analysis(project_id, job, timeout=timeout)

    def start_analysis(self, project_id: int, reason: str) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/projects/{project_id}/analyses",
            {"reason": reason, "branch_key": "main", "generate_core_understanding": False},
            idempotency_key=f"workspace-{reason}-{project_id}-{time.time_ns()}",
        )

    def wait_analysis(
        self,
        project_id: int,
        job: dict[str, Any],
        *,
        timeout: float = 2100,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        current = job
        while time.monotonic() < deadline:
            current = self.request("GET", f"/api/v1/jobs/{int(job['id'])}")
            if current.get("status") in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.5)
        if current.get("status") != "succeeded":
            raise WorkspaceError(f"analysis did not succeed for project {project_id}: {current}")
        return current

    def analyze_many(
        self, projects: list[tuple[int, str]], timeout: float = 7200
    ) -> None:
        jobs = [
            (project_id, self.start_analysis(project_id, reason))
            for project_id, reason in projects
        ]
        deadline = time.monotonic() + timeout
        remaining = {int(job["id"]): (project_id, job) for project_id, job in jobs}
        while remaining and time.monotonic() < deadline:
            for job_id, (project_id, _job) in list(remaining.items()):
                current = self.request("GET", f"/api/v1/jobs/{job_id}")
                if current.get("status") == "succeeded":
                    remaining.pop(job_id)
                elif current.get("status") in {"failed", "cancelled"}:
                    raise WorkspaceError(
                        f"analysis did not succeed for project {project_id}: {current}"
                    )
            if remaining:
                time.sleep(0.5)
        if remaining:
            raise WorkspaceError(
                "analysis batch did not finish: "
                + ",".join(str(project_id) for project_id, _job in remaining.values())
            )


def _compose(workspace: Path, project: str, *arguments: str, timeout: float = 3600) -> str:
    return _run(
        ["docker", "compose", "-p", project, "-f", str(workspace / "compose.json"), *arguments],
        timeout=timeout,
    )


def _psql(workspace: Path, project: str, database: str, sql: str | None = None, file: Path | None = None) -> str:
    command = [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        str(workspace / "compose.json"),
        "exec",
        "-T",
        "postgres",
        "psql",
        "--no-psqlrc",
        "--tuples-only",
        "--no-align",
        "--quiet",
        "--set=ON_ERROR_STOP=1",
        "-U",
        "a_system",
        "-d",
        database,
    ]
    if sql is not None:
        command.extend(["-c", sql])
        return _run(command, timeout=600)
    if file is None:
        raise WorkspaceError("psql requires SQL text or a file")
    try:
        completed = subprocess.run(
            command,
            stdin=file.open("rb"),
            check=False,
            capture_output=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError("psql schema import failed") from exc
    if completed.returncode != 0:
        raise WorkspaceError(completed.stderr[-1000:].decode(errors="replace"))
    return completed.stdout.decode(errors="replace").strip()


def _wait_ready(base_url: str, timeout: float = 180) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/health/ready", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.HTTPError):
            pass
        time.sleep(0.5)
    raise WorkspaceError("production Web did not become ready")


def _session_token(workspace: Path) -> str:
    environment = os.environ | {
        "A_SYSTEM_OIDC_ISSUER": "https://identity.performance.invalid",
        "A_SYSTEM_OIDC_CLIENT_ID": "a-system-performance",
        "A_SYSTEM_OIDC_REDIRECT_URI": "https://a-system.performance.invalid/auth/callback",
        "A_SYSTEM_OIDC_CLIENT_SECRET_FILE": str(workspace / "secrets/oidc_client_secret.txt"),
        "A_SYSTEM_SESSION_SECRET_FILE": str(workspace / "secrets/session_secret.txt"),
        "A_SYSTEM_OIDC_ADMIN_SUBJECTS": "performance-admin",
    }
    return _run(
        [
            sys.executable,
            "-c",
            "from a_system.oidc import encode_session; print(encode_session(subject='performance-admin',name='Performance Admin',role='admin'))",
        ],
        cwd=ROOT,
        env=environment,
    )


def _hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    if workspace.exists() and (workspace.is_symlink() or any(workspace.iterdir())):
        raise WorkspaceError("workspace must be a new or empty directory")
    workspace.mkdir(parents=True, exist_ok=True)
    source_revision = _digest(args.source_revision, "source revision", (40, 64))
    build_digest = _image_digest(args.image)
    image_id = f"sha256:{build_digest}"
    if args.build_digest and _digest(args.build_digest, "build digest", (64,)) != build_digest:
        raise WorkspaceError("candidate image ID differs from --build-digest")
    port = args.port or _free_port()
    try:
        network = ipaddress.ip_network(args.network_subnet, strict=True)
    except ValueError as exc:
        raise WorkspaceError("--network-subnet must be a canonical network") from exc
    if network.version != 4 or not network.is_private or network.prefixlen > 28:
        raise WorkspaceError("--network-subnet must be a private IPv4 network with at least 16 addresses")
    network_subnet = str(network)
    project = args.compose_project
    secrets_root = workspace / "secrets"
    secrets_root.mkdir()
    postgres_password = secrets.token_urlsafe(32)
    session_secret = secrets.token_urlsafe(48)
    _secret(secrets_root / "postgres_password.txt", postgres_password)
    _secret(
        secrets_root / "database_url.txt",
        "postgresql+psycopg://a_system:"
        + urllib.parse.quote(postgres_password, safe="")
        + "@postgres/a_system",
    )
    _secret(secrets_root / "oidc_client_secret.txt", secrets.token_urlsafe(32))
    _secret(secrets_root / "session_secret.txt", session_secret)
    model_arguments = (
        args.model_base_url,
        args.model_name,
        args.model_api_key_file,
    )
    if any(model_arguments) and not all(model_arguments):
        raise WorkspaceError(
            "--model-base-url, --model-name and --model-api-key-file must be used together"
        )
    model_configured = all(model_arguments)
    model_api_key = "not-used-for-non-model-gates"
    if model_configured:
        try:
            model_api_key = args.model_api_key_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise WorkspaceError("model API key file is unavailable") from exc
        if not model_api_key:
            raise WorkspaceError("model API key file is empty")
    _secret(secrets_root / "model_api_key.txt", model_api_key)
    _secret(
        secrets_root / "database_credentials.env",
        "A_SYSTEM_SECRET_SCENARIO_DB="
        + json.dumps({"username": "a_system", "password": postgres_password}, separators=(",", ":")),
    )
    compose = _compose_document(
        workspace=workspace,
        image_id=image_id,
        port=port,
        network_subnet=network_subnet,
        model_base_url=(
            args.model_base_url
            if model_configured
            else "https://model.performance.invalid/v1"
        ),
        model_name=(
            args.model_name if model_configured else "not-used-for-non-model-gates"
        ),
    )
    _write_json(workspace / "compose.json", compose)
    _write_json(
        workspace / MARKER,
        {
            "schema_version": 1,
            "source_revision": source_revision,
            "build_digest": build_digest,
            "image_id": image_id,
            "compose_project": project,
            "port": port,
            "network_subnet": network_subnet,
            "status": "preparing",
        },
    )
    benchmark_root = workspace / "benchmark"
    manifest = generate_benchmark(
        benchmark_root, source_revision=source_revision, build_digest=build_digest
    )
    verify_benchmark(benchmark_root)
    repositories = workspace / "repositories"
    repositories.mkdir()
    base_repository = repositories / "base"
    shutil.copytree(benchmark_root / "java", base_repository)
    _git_init(base_repository)
    for index in range(1, 6):
        target = repositories / f"small-update-{index}"
        clean = repositories / f"small-update-clean-{index}"
        _clone(base_repository, target)
        _clone(base_repository, clean)
        _apply_small_update(clean, index)

    _compose(workspace, project, "up", "-d", "--wait", "postgres", timeout=300)
    database_names = ["perf_base", *(f"perf_constraint_{index}" for index in range(1, 6))]
    for database in database_names:
        _psql(workspace, project, "a_system", sql=f'CREATE DATABASE "{database}"')
        _psql(workspace, project, database, file=benchmark_root / "postgres/schema.sql")
    _compose(workspace, project, "up", "-d", "--wait", "web", "worker", timeout=600)
    base_url = f"http://127.0.0.1:{port}"
    _wait_ready(base_url)
    token = _session_token(workspace)
    csrf = secrets.token_urlsafe(32)
    _secret(workspace / "session-token", token)
    _secret(workspace / "csrf-token", csrf)
    api = Api(base_url, token, csrf)
    plan = project_plan()
    ids: dict[str, Any] = {"scenario": {}, "comparison": {}}
    main_id = api.create_project(
        plan["main"], "/workspace/repositories/base", "perf_base"
    )
    api.set_retention(main_id, 20)
    ids["main"] = main_id
    for scenario, names in plan["scenario"].items():
        ids["scenario"][scenario] = []
        for index, name in enumerate(names, start=1):
            repository = (
                f"/workspace/repositories/small-update-{index}"
                if scenario == "small-update"
                else "/workspace/repositories/base"
            )
            database = (
                f"perf_constraint_{index}" if scenario == "constraint-update" else "perf_base"
            )
            ids["scenario"][scenario].append(api.create_project(name, repository, database))
    for scenario, names in plan["comparison"].items():
        ids["comparison"][scenario] = []
        for index, name in enumerate(names, start=1):
            repository = (
                f"/workspace/repositories/small-update-clean-{index}"
                if scenario == "small-update"
                else "/workspace/repositories/base"
            )
            database = (
                f"perf_constraint_{index}" if scenario == "constraint-update" else "perf_base"
            )
            ids["comparison"][scenario].append(api.create_project(name, repository, database))

    _compose(workspace, project, "up", "-d", "--scale", "worker=4", "worker", timeout=300)
    api.analyze_many(
        [(main_id, "retained-initial")]
        + [
            (project_id, "small-update-baseline")
            for project_id in ids["scenario"]["small-update"]
        ]
        + [
            (project_id, "constraint-update-baseline")
            for project_id in ids["scenario"]["constraint-update"]
        ]
    )
    for project_id in range(5):
        _psql(
            workspace,
            project,
            f"perf_constraint_{project_id + 1}",
            sql=(
                "ALTER TABLE benchmark.table_000 ADD CONSTRAINT "
                f"performance_constraint_{project_id + 1} CHECK (value_002 IS NULL OR length(value_002) >= 0)"
            ),
        )
    api.analyze_many(
        [
            (project_id, f"{scenario}-clean")
            for scenario in COMPARISON_SCENARIOS
            for project_id in ids["comparison"][scenario]
        ]
    )
    for _ in range(19):
        api.analyze(main_id, "retained-publication")
    _compose(workspace, project, "up", "-d", "--scale", "worker=1", "worker", timeout=300)
    project_detail = api.request("GET", f"/api/v1/projects/{main_id}")
    publication = project_detail.get("current_publication")
    if not isinstance(publication, dict) or not isinstance(publication.get("sequence"), int):
        raise WorkspaceError("retained project has no current publication")
    sequence = int(publication["sequence"])
    if sequence != 20:
        raise WorkspaceError(f"retained project must have exactly 20 publications, got {sequence}")
    evidence_id = int(
        _psql(
            workspace,
            project,
            "a_system",
            sql=(
                "SELECT evidence.id FROM core.evidence evidence "
                "JOIN meta.publication publication ON publication.input_id=evidence.input_id "
                f"WHERE publication.project_id={main_id} AND publication.sequence={sequence} "
                "ORDER BY evidence.id LIMIT 1"
            ),
        ).splitlines()[-1]
    )
    token = _session_token(workspace)
    _secret(workspace / "session-token", token)
    local_config = {
        "compose_file": str(workspace / "compose.json"),
        "compose_project": project,
        "docker_bin": "docker",
        "base_url": base_url,
        "project_id": main_id,
        "publication_sequence": sequence,
        "evidence_id": evidence_id,
        "session_token_file": str(workspace / "session-token"),
        "csrf_token_file": str(workspace / "csrf-token"),
        "page_paths": [
            f"/api/v1/projects/{main_id}/overview",
            f"/api/v1/projects/{main_id}/data-objects?limit=200",
            f"/api/v1/projects/{main_id}/flows?limit=200",
        ],
        "background_paths": [
            f"/api/v1/projects/{main_id}/data-objects?limit=200",
            f"/api/v1/projects/{main_id}/flows?limit=200",
        ],
        "artifact_root": "/var/lib/a-system/artifacts",
        "joern_cache_path": "/var/lib/a-system/joern-cache",
        "scenario_project_ids": ids["scenario"],
        "comparison_project_ids": ids["comparison"],
        "prepare_commands": {
            "small-update": [
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "apply-small-update",
                    "--workspace",
                    str(workspace),
                    "--run-index",
                    str(index),
                ]
                for index in range(1, 6)
            ]
        },
    }
    local_config["scenario_project_ids"]["initial-model"] = ids["scenario"][
        "initial-deterministic"
    ]
    _write_json(workspace / "local-probe.json", local_config)
    environment_path = workspace / "environment.json"
    _run(
        [
            sys.executable,
            str(ROOT / "scripts/performance_environment.py"),
            "--output",
            str(environment_path),
            "--source-revision",
            source_revision,
            "--build-digest",
            build_digest,
            "--compose-file",
            str(workspace / "compose.json"),
            "--project-name",
            project,
        ],
        timeout=120,
    )
    environment = _load(environment_path, "performance environment evidence")
    host = environment.get("host")
    if not isinstance(host, dict):
        raise WorkspaceError("performance environment evidence has no host object")
    metadata = {
        "source_revision": source_revision,
        "build_digest": build_digest,
        "target": {
            "cpu_count": host.get("cpu_count"),
            "memory_gib": host.get("memory_bytes", 0) / (1024**3),
            "disk_type": host.get("disk_type"),
            "topology": "Web, Worker and PostgreSQL on one host",
        },
        "benchmark": manifest["benchmark"],
        "environment_evidence_file": str(environment_path),
        "environment_evidence_sha256": _hash_file(environment_path),
        "workload_manifest_file": str(benchmark_root / "benchmark-manifest.json"),
        "workload_manifest_sha256": _hash_file(benchmark_root / "benchmark-manifest.json"),
    }
    _write_json(workspace / "performance-metadata.json", metadata)
    probe_command = [
        sys.executable,
        str(ROOT / "scripts/local_compose_performance_probe.py"),
    ]
    production_config = {
        "schema_version": 1,
        "source_revision": source_revision,
        "build_digest": build_digest,
        "evidence_dir": str(workspace / "raw"),
        "scenarios": {
            scenario: {
                "command": [*probe_command, "--scenario", scenario],
                "timeout_seconds": 2400,
            }
            for scenario in (*SCENARIOS, "initial-model")
        },
    }
    _write_json(workspace / "production-performance.json", production_config)
    state = {
        "schema_version": 1,
        "source_revision": source_revision,
        "build_digest": build_digest,
        "image_id": image_id,
        "compose_project": project,
        "port": port,
        "project_ids": ids,
        "main_project_id": main_id,
        "publication_sequence": sequence,
        "evidence_id": evidence_id,
        "model_configured": model_configured,
        "status": "prepared",
    }
    _write_json(workspace / MARKER, state)
    return state


def _apply_update(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state = _load(workspace / MARKER, "workspace marker")
    if state.get("status") != "prepared":
        raise WorkspaceError("workspace is not prepared")
    if args.run_index < 1 or args.run_index > 5:
        raise WorkspaceError("run index must be between 1 and 5")
    repository = workspace / f"repositories/small-update-{args.run_index}"
    _apply_small_update(repository, args.run_index)
    return {"status": "updated", "run_index": args.run_index}


def _refresh_candidate(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state = _load(workspace / MARKER, "workspace marker")
    if state.get("status") != "prepared":
        raise WorkspaceError("workspace is not prepared")
    reports = workspace / "reports"
    raw = workspace / "raw"
    if any(path.is_file() for root in (reports, raw) if root.exists() for path in root.rglob("*")):
        raise WorkspaceError("candidate evidence cannot be refreshed after observations exist")

    source_revision = _digest(args.source_revision, "source revision", (40, 64))
    build_digest = _image_digest(args.image)
    if state.get("build_digest") != build_digest:
        raise WorkspaceError("candidate image differs from the prepared workspace")
    project = state.get("compose_project")
    if not isinstance(project, str) or not project:
        raise WorkspaceError("workspace marker has no Compose project")

    benchmark_root = workspace / "benchmark"
    manifest_path = benchmark_root / "benchmark-manifest.json"
    manifest = _load(manifest_path, "benchmark manifest")
    if manifest.get("build_digest") != build_digest:
        raise WorkspaceError("benchmark manifest candidate differs")
    manifest["source_revision"] = source_revision
    _write_json(manifest_path, manifest)
    verify_benchmark(benchmark_root)

    environment_path = workspace / "environment.json"
    refreshed_environment_path = workspace / f".environment-{secrets.token_hex(8)}.json"
    _run(
        [
            sys.executable,
            str(ROOT / "scripts/performance_environment.py"),
            "--output",
            str(refreshed_environment_path),
            "--source-revision",
            source_revision,
            "--build-digest",
            build_digest,
            "--compose-file",
            str(workspace / "compose.json"),
            "--project-name",
            project,
        ],
        timeout=120,
    )
    os.replace(refreshed_environment_path, environment_path)
    environment = _load(environment_path, "performance environment evidence")
    host = environment.get("host")
    benchmark = manifest.get("benchmark")
    if not isinstance(host, dict) or not isinstance(benchmark, dict):
        raise WorkspaceError("refreshed environment or benchmark evidence is incomplete")
    metadata = {
        "source_revision": source_revision,
        "build_digest": build_digest,
        "target": {
            "cpu_count": host.get("cpu_count"),
            "memory_gib": host.get("memory_bytes", 0) / (1024**3),
            "disk_type": host.get("disk_type"),
            "topology": "Web, Worker and PostgreSQL on one host",
        },
        "benchmark": benchmark,
        "environment_evidence_file": str(environment_path),
        "environment_evidence_sha256": _hash_file(environment_path),
        "workload_manifest_file": str(manifest_path),
        "workload_manifest_sha256": _hash_file(manifest_path),
    }
    _write_json(workspace / "performance-metadata.json", metadata)

    production_path = workspace / "production-performance.json"
    production = _load(production_path, "production performance config")
    if production.get("build_digest") != build_digest:
        raise WorkspaceError("production runner candidate differs")
    production["source_revision"] = source_revision
    _write_json(production_path, production)
    state["source_revision"] = source_revision
    _write_json(workspace / MARKER, state)
    return {
        "status": "refreshed",
        "source_revision": source_revision,
        "build_digest": build_digest,
    }


def _configure_model(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state_path = workspace / MARKER
    state = _load(state_path, "workspace marker")
    if state.get("status") != "prepared":
        raise WorkspaceError("workspace is not prepared")
    if state.get("model_configured") is True:
        raise WorkspaceError("workspace model Provider is already configured")
    summary = _load(workspace / "reports/non-model-summary.json", "non-model summary")
    non_model = summary.get("non_model_scenarios")
    if (
        summary.get("status") != "passed"
        or summary.get("source_revision") != state.get("source_revision")
        or summary.get("build_digest") != state.get("build_digest")
        or not isinstance(non_model, dict)
        or set(non_model) != set(SCENARIOS)
        or any(value != "passed" for value in non_model.values())
    ):
        raise WorkspaceError("all non-model scenarios must pass before model configuration")
    for root in (workspace / "raw", workspace / "reports/raw"):
        if root.exists() and any(root.glob("initial-model-*.json")):
            raise WorkspaceError("initial-model observations already exist")
    project = state.get("compose_project")
    if not isinstance(project, str) or not project:
        raise WorkspaceError("workspace marker has no Compose project")
    active = _psql(
        workspace,
        project,
        "a_system",
        sql="SELECT count(*) FROM meta.analysis_job WHERE status IN ('queued', 'running')",
    )
    if active.strip() != "0":
        raise WorkspaceError("model configuration requires zero queued or running jobs")
    parsed = urllib.parse.urlsplit(args.model_base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WorkspaceError("model base URL must be an absolute HTTP(S) URL")
    if not args.model_name.strip():
        raise WorkspaceError("model name must be non-empty")
    try:
        model_api_key = args.model_api_key_file.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise WorkspaceError("model API key file is unavailable") from exc
    if not model_api_key:
        raise WorkspaceError("model API key file is empty")

    compose_path = workspace / "compose.json"
    local_path = workspace / "local-probe.json"
    production_path = workspace / "production-performance.json"
    secret_path = workspace / "secrets/model_api_key.txt"
    originals = {
        path: path.read_bytes()
        for path in (compose_path, local_path, production_path, secret_path)
    }
    compose = _load(compose_path, "Compose document")
    services = compose.get("services")
    if not isinstance(services, dict):
        raise WorkspaceError("Compose document has no services")
    for service_name in ("web", "worker"):
        service = services.get(service_name)
        environment = service.get("environment") if isinstance(service, dict) else None
        if not isinstance(environment, dict):
            raise WorkspaceError(f"Compose {service_name} environment is unavailable")
        environment.update(
            {
                "A_SYSTEM_MODEL_BASE_URL": args.model_base_url,
                "A_SYSTEM_MODEL_NAME": args.model_name,
                "A_SYSTEM_MODEL_TIMEOUT_SECONDS": str(MODEL_TIMEOUT_SECONDS),
                "A_SYSTEM_MODEL_MAX_TASKS": str(MODEL_MAX_TASKS),
                "A_SYSTEM_MODEL_MAX_INPUT_TOKENS": str(MODEL_MAX_INPUT_TOKENS),
            }
        )
    local_config = _load(local_path, "local probe config")
    local_config["model_timeout_seconds"] = MODEL_TIMEOUT_SECONDS
    production = _load(production_path, "production performance config")
    configuration = _model_configuration(args.model_base_url, args.model_name)
    model_config_hash = _canonical_hash(configuration)
    production["model_config_hash"] = model_config_hash

    try:
        _write_json(compose_path, compose)
        _write_json(local_path, local_config)
        _write_json(production_path, production)
        _secret(secret_path, model_api_key)
        _compose(
            workspace,
            project,
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            "--scale",
            "worker=1",
            "web",
            "worker",
            timeout=600,
        )
        _wait_ready(f"http://127.0.0.1:{int(state['port'])}")
        model_environment_path = workspace / "model-environment.json"
        _run(
            [
                sys.executable,
                str(ROOT / "scripts/performance_environment.py"),
                "--output",
                str(model_environment_path),
                "--source-revision",
                str(state["source_revision"]),
                "--build-digest",
                str(state["build_digest"]),
                "--compose-file",
                str(compose_path),
                "--project-name",
                project,
            ],
            timeout=120,
        )
        base_metadata = _load(workspace / "performance-metadata.json", "performance metadata")
        model_environment = _load(model_environment_path, "model environment evidence")
        host = model_environment.get("host")
        if not isinstance(host, dict):
            raise WorkspaceError("model environment evidence has no host object")
        model_metadata = dict(base_metadata)
        model_metadata.update(
            {
                "model_config_hash": model_config_hash,
                "target": {
                    "cpu_count": host.get("cpu_count"),
                    "memory_gib": host.get("memory_bytes", 0) / (1024**3),
                    "disk_type": host.get("disk_type"),
                    "topology": "Web, Worker and PostgreSQL on one host",
                },
                "environment_evidence_file": str(model_environment_path),
                "environment_evidence_sha256": _hash_file(model_environment_path),
            }
        )
        _write_json(workspace / "model-performance-metadata.json", model_metadata)
    except Exception as exc:
        for path, payload in originals.items():
            path.write_bytes(payload)
        secret_path.chmod(0o600)
        try:
            _compose(
                workspace,
                project,
                "up",
                "-d",
                "--no-deps",
                "--force-recreate",
                "--scale",
                "worker=1",
                "web",
                "worker",
                timeout=600,
            )
        except WorkspaceError:
            pass
        if isinstance(exc, WorkspaceError):
            raise
        raise WorkspaceError("model configuration failed and was rolled back") from exc

    state["model_configured"] = True
    state["model_config_hash"] = model_config_hash
    _write_json(state_path, state)
    return {
        "status": "model-configured",
        "model_config_hash": model_config_hash,
        "worker_replicas": 1,
    }


def _run_non_model(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state = _load(workspace / MARKER, "workspace marker")
    if state.get("status") != "prepared":
        raise WorkspaceError("workspace is not prepared")
    environment = os.environ | {
        "A_SYSTEM_LOCAL_PERFORMANCE_PROBE_CONFIG": str(workspace / "local-probe.json"),
        "A_SYSTEM_PERFORMANCE_CONFIG_FILE": str(workspace / "production-performance.json"),
    }
    report_root = workspace / "reports"
    report_root.mkdir(exist_ok=True)
    statuses: dict[str, str] = {}
    for scenario in SCENARIOS:
        _run(
            [
                str(ROOT / "scripts/verify.sh"),
                "performance-acceptance",
                "--scenario",
                scenario,
                "--report-dir",
                str(report_root),
                "--runner",
                str(ROOT / "scripts/production_performance_runner.py"),
                "--metadata-file",
                str(workspace / "performance-metadata.json"),
            ],
            timeout=13000,
            cwd=ROOT,
            env=environment,
        )
        report = _load(report_root / f"{scenario}.json", f"{scenario} report")
        statuses[scenario] = str(report.get("status"))
    initial_model = {
        "schema_version": 1,
        "scenario": "initial-model",
        "status": "not-run",
        "reason": "real model Provider configuration is unavailable; synthetic results are forbidden",
        "source_revision": state["source_revision"],
        "build_digest": state["build_digest"],
    }
    _write_json(report_root / "initial-model.json", initial_model)
    summary = {
        "schema_version": 1,
        "status": "passed" if all(value == "passed" for value in statuses.values()) else "failed",
        "source_revision": state["source_revision"],
        "build_digest": state["build_digest"],
        "non_model_scenarios": statuses,
        "initial_model": "not-run",
    }
    _write_json(report_root / "non-model-summary.json", summary)
    return summary


def _run_model(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state = _load(workspace / MARKER, "workspace marker")
    if state.get("status") != "prepared":
        raise WorkspaceError("workspace is not prepared")
    if state.get("model_configured") is not True:
        raise WorkspaceError("workspace has no real model Provider configuration")
    environment = os.environ | {
        "A_SYSTEM_LOCAL_PERFORMANCE_PROBE_CONFIG": str(workspace / "local-probe.json"),
        "A_SYSTEM_PERFORMANCE_CONFIG_FILE": str(workspace / "production-performance.json"),
    }
    report_root = (args.report_dir or workspace / "reports").resolve()
    report_root.mkdir(parents=True, exist_ok=True)
    _run(
        [
            str(ROOT / "scripts/verify.sh"),
            "performance-acceptance",
            "--scenario",
            "initial-model",
            "--report-dir",
            str(report_root),
            "--runner",
            str(ROOT / "scripts/production_performance_runner.py"),
            "--metadata-file",
            str(workspace / "model-performance-metadata.json"),
        ],
        timeout=13000,
        cwd=ROOT,
        env=environment,
    )
    report = _load(report_root / "initial-model.json", "initial-model report")
    if report.get("model_config_hash") != state.get("model_config_hash"):
        raise WorkspaceError("initial-model report differs from the configured model")
    summary_path = report_root / "non-model-summary.json"
    if summary_path.is_file():
        summary = _load(summary_path, "non-model summary")
        non_model = summary.get("non_model_scenarios")
        if (
            summary.get("source_revision") != state["source_revision"]
            or summary.get("build_digest") != state["build_digest"]
            or not isinstance(non_model, dict)
            or set(non_model) != set(SCENARIOS)
        ):
            raise WorkspaceError("non-model summary is not bound to the same candidate")
        summary["initial_model"] = str(report.get("status"))
        summary["model_config_hash"] = state["model_config_hash"]
        summary["status"] = (
            "passed"
            if report.get("status") == "passed"
            and all(value == "passed" for value in non_model.values())
            else "failed"
        )
        _write_json(summary_path, summary)
    return report


def _cleanup(args: argparse.Namespace) -> dict[str, Any]:
    workspace = args.workspace.resolve()
    state = _load(workspace / MARKER, "workspace marker")
    _compose(
        workspace,
        str(state["compose_project"]),
        "down",
        "-v",
        "--remove-orphans",
        timeout=600,
    )
    return {"status": "stopped", "workspace": str(workspace)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and run local production P5 evidence")
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--workspace", type=Path, required=True)
    prepare.add_argument("--image", required=True)
    prepare.add_argument("--source-revision", required=True)
    prepare.add_argument("--build-digest")
    prepare.add_argument("--compose-project", default="a-system-performance")
    prepare.add_argument("--port", type=int)
    prepare.add_argument("--network-subnet", default="172.30.0.0/24")
    prepare.add_argument("--model-base-url")
    prepare.add_argument("--model-name")
    prepare.add_argument("--model-api-key-file", type=Path)
    update = sub.add_parser("apply-small-update")
    update.add_argument("--workspace", type=Path, required=True)
    update.add_argument("--run-index", type=int, required=True)
    run = sub.add_parser("run-non-model")
    run.add_argument("--workspace", type=Path, required=True)
    run_model = sub.add_parser("run-model")
    run_model.add_argument("--workspace", type=Path, required=True)
    run_model.add_argument("--report-dir", type=Path)
    configure_model = sub.add_parser("configure-model")
    configure_model.add_argument("--workspace", type=Path, required=True)
    configure_model.add_argument("--model-base-url", required=True)
    configure_model.add_argument("--model-name", required=True)
    configure_model.add_argument("--model-api-key-file", type=Path, required=True)
    refresh = sub.add_parser("refresh-candidate")
    refresh.add_argument("--workspace", type=Path, required=True)
    refresh.add_argument("--image", required=True)
    refresh.add_argument("--source-revision", required=True)
    cleanup = sub.add_parser("cleanup")
    cleanup.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = _prepare(args)
        elif args.command == "apply-small-update":
            result = _apply_update(args)
        elif args.command == "run-non-model":
            result = _run_non_model(args)
        elif args.command == "run-model":
            result = _run_model(args)
        elif args.command == "configure-model":
            result = _configure_model(args)
        elif args.command == "refresh-candidate":
            result = _refresh_candidate(args)
        else:
            result = _cleanup(args)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (WorkspaceError, OSError, TypeError, ValueError) as exc:
        print(f"performance workspace failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
