from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from release_status_init import _source_revision

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run(script: str, environment: dict[str, str], expected: int, status: str) -> None:
    result = subprocess.run(
        [str(REPOSITORY_ROOT / "scripts" / script)],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if result.returncode != expected:
        raise AssertionError(
            f"{script}: expected {expected}, got {result.returncode}: "
            f"{result.stdout}{result.stderr}"
        )
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    if not lines or json.loads(lines[-1])["status"] != status:
        raise AssertionError(f"{script}: missing {status} summary: {result.stdout}")


def _repository_decision_contract(root: Path) -> int:
    commands: list[list[str]] = []
    for revision_length in (40, 64):
        artifact = root / "repository-gate-evidence" / f"G01-{revision_length}"
        artifact.mkdir(parents=True)
        log = artifact / "static.log"
        log.write_text("scenario passed\n", encoding="utf-8")
        backend_log = artifact / "backend.log"
        backend_log.write_text("backend scenario passed\n", encoding="utf-8")
        decision = artifact / "decision.json"
        command = [
            sys.executable,
            str(REPOSITORY_ROOT / "scripts" / "write_ci_gate_report.py"),
            "--gate",
            "G01",
            "--source-revision",
            "a" * revision_length,
            "--output",
            str(decision),
            "--evidence",
            str(log),
            "--evidence",
            str(backend_log),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise AssertionError(
                f"repository decision was not created: {result.stdout}{result.stderr}"
            )
        report = json.loads(decision.read_text(encoding="utf-8"))
        if (
            report["source_revision"] != "a" * revision_length
            or report["evidence"][0]["path"] != "static.log"
        ):
            raise AssertionError("repository decision lost its portable candidate identity")
        commands.append(command)

    command = commands[-1]
    artifact = Path(command[command.index("--output") + 1]).parent
    log = artifact / "static.log"
    outside = root / "outside.log"
    outside.write_text("outside\n", encoding="utf-8")
    rejected_command = command.copy()
    rejected_command[rejected_command.index("--output") + 1] = str(artifact / "outside.json")
    rejected_command[rejected_command.index(str(log))] = str(outside)
    rejected = subprocess.run(
        rejected_command,
        capture_output=True,
        text=True,
        check=False,
    )
    if rejected.returncode == 0:
        raise AssertionError("repository decision accepted evidence outside its artifact directory")
    for invalid_length in (41, 63):
        invalid_command = command.copy()
        invalid_command[invalid_command.index("--source-revision") + 1] = "a" * invalid_length
        invalid_command[invalid_command.index("--output") + 1] = str(
            artifact / f"invalid-{invalid_length}.json"
        )
        invalid = subprocess.run(
            invalid_command,
            capture_output=True,
            text=True,
            check=False,
        )
        if invalid.returncode == 0:
            raise AssertionError("repository decision accepted an invalid revision length")
    return 5


def _release_image_artifact_contract(root: Path) -> int:
    tool = str(REPOSITORY_ROOT / "scripts" / "release_image_artifact.py")
    local_tool = str(REPOSITORY_ROOT / "scripts" / "local_release_image.py")
    cases = (
        (40, ["--producer-run-id", "123"], "git-workflow"),
        (64, ["--producer-run-id", "123"], "tree-workflow"),
    )
    for revision_length, producer_identity, case_name in cases:
        image_root = root / f"release-candidate-evidence-{case_name}"
        image_root.mkdir()
        archive = image_root / "image.tar.gz"
        original_archive = b"synthetic immutable image archive\n"
        archive.write_bytes(original_archive)
        descriptor = image_root / "release-image.json"
        common = [
            "--descriptor",
            str(descriptor),
            "--source-revision",
            "a" * revision_length,
            "--build-digest",
            "b" * 64,
        ]
        created = subprocess.run(
            [
                sys.executable,
                tool,
                "create",
                *common,
                "--archive",
                str(archive),
                *producer_identity,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            raise AssertionError(f"release image descriptor creation failed: {created.stderr}")
        verified = subprocess.run(
            [sys.executable, tool, "verify", *common],
            capture_output=True,
            text=True,
            check=False,
        )
        if verified.returncode != 0:
            raise AssertionError(f"release image artifact verification failed: {verified.stderr}")
        wrong_digest = common.copy()
        wrong_digest[wrong_digest.index("--build-digest") + 1] = "c" * 64
        rejected_digest = subprocess.run(
            [sys.executable, tool, "verify", *wrong_digest],
            capture_output=True,
            text=True,
            check=False,
        )
        if rejected_digest.returncode == 0:
            raise AssertionError("release image artifact accepted the wrong build digest")
        archive.write_bytes(b"tampered image archive\n")
        tampered = subprocess.run(
            [sys.executable, tool, "verify", *common],
            capture_output=True,
            text=True,
            check=False,
        )
        if tampered.returncode == 0:
            raise AssertionError("release image artifact accepted a tampered archive")
        archive.write_bytes(original_archive)

    local_root = root / "release-candidate-evidence-tree-local"
    local_root.mkdir()
    context = REPOSITORY_ROOT
    dockerfile = REPOSITORY_ROOT / "backend" / "Dockerfile"
    calls = local_root / "docker-calls.log"
    fake_docker = local_root / "docker"
    fake_docker.write_text(
        """#!/usr/bin/env python3
import os
import pathlib
import sys

args = sys.argv[1:]
with pathlib.Path(os.environ["FAKE_DOCKER_CALLS"]).open("a", encoding="utf-8") as handle:
    handle.write(" ".join(args) + "\\n")
if args == ["--version"]:
    print("Docker version 99.0.0, build acceptance")
elif args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
    print("sha256:" + "b" * 64)
elif args[:3] == ["image", "save", "--output"]:
    pathlib.Path(args[3]).write_bytes(b"controlled docker image archive\\n")
elif args and args[0] == "build":
    print("controlled build passed")
else:
    raise SystemExit(2)
""",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    local_archive = local_root / "image.tar"
    local_manifest = local_root / "image-build.json"
    local_descriptor = local_root / "release-image.json"
    local_environment = os.environ.copy()
    local_environment.update(
        {"DOCKER_BIN": str(fake_docker), "FAKE_DOCKER_CALLS": str(calls)}
    )
    source_revision = _source_revision(REPOSITORY_ROOT)
    built = subprocess.run(
        [
            sys.executable,
            local_tool,
            "--context",
            str(context),
            "--dockerfile",
            str(dockerfile),
            "--archive",
            str(local_archive),
            "--manifest",
            str(local_manifest),
            "--descriptor",
            str(local_descriptor),
            "--source-revision",
            source_revision,
            "--invocation-id",
            "local-acceptance-123",
        ],
        env=local_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if built.returncode != 0:
        raise AssertionError(f"local image build failed: {built.stdout}{built.stderr}")
    docker_calls = calls.read_text(encoding="utf-8")
    for expected in ("build --file", "image inspect --format", "image save --output"):
        if expected not in docker_calls:
            raise AssertionError(f"local image entrypoint did not execute Docker {expected}")
    local_common = [
        "--descriptor",
        str(local_descriptor),
        "--source-revision",
        source_revision,
        "--build-digest",
        "b" * 64,
    ]
    if subprocess.run(
        [sys.executable, tool, "verify", *local_common],
        capture_output=True,
        text=True,
        check=False,
    ).returncode != 0:
        raise AssertionError("local image descriptor did not verify")
    original_archive = local_archive.read_bytes()
    local_archive.write_text("arbitrary text archive\n", encoding="utf-8")
    if subprocess.run(
        [sys.executable, tool, "verify", *local_common],
        capture_output=True,
        text=True,
        check=False,
    ).returncode == 0:
        raise AssertionError("local image descriptor accepted an arbitrary text archive")
    local_archive.write_bytes(original_archive)
    original_manifest = local_manifest.read_bytes()
    original_descriptor = local_descriptor.read_bytes()
    tampered_manifest = json.loads(original_manifest)
    tampered_manifest["steps"][0]["command"][1] = "not-build"
    local_manifest.write_text(json.dumps(tampered_manifest) + "\n", encoding="utf-8")
    tampered_descriptor = json.loads(original_descriptor)
    tampered_descriptor["build_manifest_sha256"] = hashlib.sha256(
        local_manifest.read_bytes()
    ).hexdigest()
    local_descriptor.write_text(json.dumps(tampered_descriptor) + "\n", encoding="utf-8")
    if subprocess.run(
        [sys.executable, tool, "verify", *local_common],
        capture_output=True,
        text=True,
        check=False,
    ).returncode == 0:
        raise AssertionError("local image descriptor accepted a tampered build command")
    local_manifest.write_bytes(original_manifest)
    local_descriptor.write_bytes(original_descriptor)
    outside_logs = root / "outside-image-logs"
    outside_logs.mkdir()
    outside_log = outside_logs / "build.stdout.log"
    outside_log.write_text("controlled build passed\n", encoding="utf-8")
    (local_root / "linked-logs").symlink_to(outside_logs, target_is_directory=True)
    escaped_manifest = json.loads(original_manifest)
    escaped_manifest["steps"][0]["stdout"] = {
        "path": "linked-logs/build.stdout.log",
        "sha256": hashlib.sha256(outside_log.read_bytes()).hexdigest(),
    }
    local_manifest.write_text(json.dumps(escaped_manifest) + "\n", encoding="utf-8")
    escaped_descriptor = json.loads(original_descriptor)
    escaped_descriptor["build_manifest_sha256"] = hashlib.sha256(
        local_manifest.read_bytes()
    ).hexdigest()
    local_descriptor.write_text(json.dumps(escaped_descriptor) + "\n", encoding="utf-8")
    if subprocess.run(
        [sys.executable, tool, "verify", *local_common],
        capture_output=True,
        text=True,
        check=False,
    ).returncode == 0:
        raise AssertionError("local image descriptor accepted a symbolic path escape")
    local_manifest.write_bytes(original_manifest)
    local_descriptor.write_bytes(original_descriptor)
    reversed_time_manifest = json.loads(original_manifest)
    reversed_time_manifest["started_at"] = "2030-01-02T00:00:00+00:00"
    reversed_time_manifest["finished_at"] = "2030-01-01T00:00:00+00:00"
    local_manifest.write_text(json.dumps(reversed_time_manifest) + "\n", encoding="utf-8")
    reversed_time_descriptor = json.loads(original_descriptor)
    reversed_time_descriptor["build_manifest_sha256"] = hashlib.sha256(
        local_manifest.read_bytes()
    ).hexdigest()
    local_descriptor.write_text(
        json.dumps(reversed_time_descriptor) + "\n", encoding="utf-8"
    )
    if subprocess.run(
        [sys.executable, tool, "verify", *local_common],
        capture_output=True,
        text=True,
        check=False,
    ).returncode == 0:
        raise AssertionError("local image descriptor accepted reversed build timestamps")
    local_manifest.write_bytes(original_manifest)
    local_descriptor.write_bytes(original_descriptor)
    existing_logs = subprocess.run(
        [
            sys.executable,
            local_tool,
            "--context",
            str(context),
            "--dockerfile",
            str(dockerfile),
            "--archive",
            str(local_root / "second-image.tar"),
            "--manifest",
            str(local_root / "second-image-build.json"),
            "--descriptor",
            str(local_root / "second-release-image.json"),
            "--source-revision",
            source_revision,
            "--invocation-id",
            "local-acceptance-second",
        ],
        env=local_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if existing_logs.returncode == 0:
        raise AssertionError("local image entrypoint reused existing build logs")
    invalid_root = root / "release-candidate-evidence-invalid"
    invalid_root.mkdir()
    invalid_archive = invalid_root / "image.tar.gz"
    invalid_archive.write_bytes(b"synthetic immutable image archive\n")
    for invalid_length in (41, 63):
        invalid = subprocess.run(
            [
                sys.executable,
                tool,
                "create",
                "--descriptor",
                str(invalid_root / f"release-image-{invalid_length}.json"),
                "--source-revision",
                "a" * invalid_length,
                "--build-digest",
                "b" * 64,
                "--archive",
                str(invalid_archive),
                "--producer-run-id",
                "123",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if invalid.returncode == 0:
            raise AssertionError("release image artifact accepted an invalid revision length")
    for name, revision, identity in (
        ("local-git", "a" * 40, ["--invocation-id", "local-acceptance-123"]),
        ("empty-local", "a" * 64, ["--invocation-id", ""]),
        (
            "mixed-mode",
            "a" * 64,
            ["--producer-run-id", "123", "--invocation-id", "local-acceptance-123"],
        ),
    ):
        rejected = subprocess.run(
            [
                sys.executable,
                tool,
                "create",
                "--descriptor",
                str(invalid_root / f"release-image-{name}.json"),
                "--source-revision",
                revision,
                "--build-digest",
                "b" * 64,
                "--archive",
                str(invalid_archive),
                *identity,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if rejected.returncode == 0:
            raise AssertionError(f"release image artifact accepted {name} provenance")
    invalid_local = subprocess.run(
        [
            sys.executable,
            local_tool,
            "--context",
            str(context),
            "--dockerfile",
            str(dockerfile),
            "--archive",
            str(invalid_root / "local-40.tar"),
            "--manifest",
            str(invalid_root / "local-40-build.json"),
            "--descriptor",
            str(invalid_root / "local-40.json"),
            "--source-revision",
            "a" * 40,
            "--invocation-id",
            "local-acceptance-123",
        ],
        env=local_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if invalid_local.returncode == 0:
        raise AssertionError("local image entrypoint accepted a 40-character Git revision")
    (invalid_root / "build.stdout.log").symlink_to(outside_log)
    symbolic_log = subprocess.run(
        [
            sys.executable,
            local_tool,
            "--context",
            str(context),
            "--dockerfile",
            str(dockerfile),
            "--archive",
            str(invalid_root / "symbolic-log.tar"),
            "--manifest",
            str(invalid_root / "symbolic-log-build.json"),
            "--descriptor",
            str(invalid_root / "symbolic-log.json"),
            "--source-revision",
            source_revision,
            "--invocation-id",
            "local-symbolic-log",
        ],
        env=local_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if symbolic_log.returncode == 0:
        raise AssertionError("local image entrypoint accepted a symbolic build log")
    wrong_context = invalid_root / "context"
    wrong_context.mkdir()
    for name, candidate_context, candidate_source in (
        ("wrong-context", wrong_context, source_revision),
        ("wrong-source", context, "f" * 64),
    ):
        rejected_local = subprocess.run(
            [
                sys.executable,
                local_tool,
                "--context",
                str(candidate_context),
                "--dockerfile",
                str(dockerfile),
                "--archive",
                str(invalid_root / f"{name}.tar"),
                "--manifest",
                str(invalid_root / f"{name}-build.json"),
                "--descriptor",
                str(invalid_root / f"{name}.json"),
                "--source-revision",
                candidate_source,
                "--invocation-id",
                f"local-{name}",
            ],
            env=local_environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if rejected_local.returncode == 0:
            raise AssertionError(f"local image entrypoint accepted {name}")
    return 23


def _sql_audit_contract(root: Path) -> int:
    audit = REPOSITORY_ROOT / "scripts" / "audit_postgres_sql.py"
    log = root / "sql-audit.log"
    report = root / "sql-audit.json"
    prefix = (
        "postgres-acceptance-1 | A_SYSTEM_SQL_AUDIT|"
        "user=a_system_catalog_reader|db=a_system_test|"
        "app=a-system-metadata-capture|pid=42| LOG: statement: "
    )
    cases = (
        ("no-capture-statement", "SELECT 1", 1, "a-system-permission-probe"),
        ("catalog", "SELECT c.oid FROM pg_catalog.pg_class AS c", 0, None),
        (
            "string-literal",
            "SELECT 'FROM business.refund' FROM pg_catalog.pg_class",
            0,
            None,
        ),
        ("from", "SELECT * FROM business.refund", 1, None),
        ("join", "SELECT 1 FROM pg_catalog.pg_class JOIN business.refund ON true", 1, None),
        ("table", "TABLE business.refund", 1, None),
        ("copy", "COPY business.refund TO STDOUT", 1, None),
    )
    for name, statement, expected, application in cases:
        line_prefix = prefix
        if application is not None:
            line_prefix = line_prefix.replace(
                "app=a-system-metadata-capture", f"app={application}"
            )
        log.write_text(f"{line_prefix}{statement}\n", encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                str(audit),
                "--log",
                str(log),
                "--output",
                str(report),
                "--postgres-version",
                "contract",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if result.returncode != expected:
            raise AssertionError(
                f"SQL audit case {name} expected {expected}, got {result.returncode}: "
                f"{result.stdout}{result.stderr}"
            )
        payload = json.loads(report.read_text(encoding="utf-8"))
        if expected == 0 and payload["business_select_count"] != 0:
            raise AssertionError(f"SQL audit case {name} produced a false positive")
        if expected == 1 and name != "no-capture-statement" and not payload["violations"]:
            raise AssertionError(f"SQL audit case {name} did not record its violation")
        if name == "no-capture-statement" and payload["statement_count"] != 0:
            raise AssertionError("SQL audit accepted another application's statement")
    return len(cases)


def _workspace(root: Path) -> tuple[Path, dict[str, str]]:
    repository = root / "repository"
    tools = root / "tools"
    tools.mkdir()
    (repository / "backend").mkdir(parents=True)
    (repository / "frontend").mkdir()
    (repository / "deploy" / "secrets").mkdir(parents=True)
    (repository / ".github" / "workflows").mkdir(parents=True)
    (repository / ".github" / "workflows" / "acceptance.yml").write_text(
        "steps:\n  - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4\n",
        encoding="utf-8",
    )
    (repository / "backend" / "requirements.lock").write_text("example==1\n", encoding="utf-8")
    (repository / "frontend" / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (repository / "deploy" / "compose.postgres-test.yaml").write_text(
        "services: {}\n", encoding="utf-8"
    )
    (repository / "deploy" / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (repository / ".dockerignore").write_text(
        ".git\n.venv\nartifacts\nbuild\nfrontend/node_modules\ndeploy/secrets/*\n",
        encoding="utf-8",
    )
    for name in (
        "postgres_password.txt",
        "database_url.txt",
        "oidc_client_secret.txt",
        "session_secret.txt",
        "model_api_key.txt",
        "database_credentials.env",
    ):
        (repository / "deploy" / "secrets" / name).write_text("acceptance\n", encoding="utf-8")

    docker = tools / "docker"
    _executable(
        docker,
        """#!/usr/bin/env bash
set -euo pipefail
printf 'POSTGRES_IMAGE=%s %s\n' "${POSTGRES_IMAGE:-}" "$*" >> "$FAKE_DOCKER_LOG"
if [[ "$1" == info ]] || [[ "$*" == "compose version" ]]; then
  exit 0
fi
if [[ "$*" == "image inspect --format {{.Id}} "* ]]; then
  printf 'sha256:%s\n' "${FAKE_IMAGE_DIGEST:-$(printf 'b%.0s' {1..64})}"
  exit 0
fi
if [[ "$*" == *" up "* ]]; then
  if [[ -n "${FAKE_DOCKER_NETWORK_VERSION:-}" && "${POSTGRES_IMAGE:-}" == "postgres:$FAKE_DOCKER_NETWORK_VERSION" ]]; then
    echo 'network is unreachable' >&2
    exit 7
  fi
  if [[ -n "${FAKE_DOCKER_FAIL_VERSION:-}" && "${POSTGRES_IMAGE:-}" == "postgres:$FAKE_DOCKER_FAIL_VERSION" ]]; then
    echo 'acceptance container failed' >&2
    exit 7
  fi
  if [[ "${FAKE_DOCKER_UP_FAIL:-0}" == 1 ]]; then
    echo 'application startup failed' >&2
    exit 7
  fi
fi
if [[ "$*" == *" stop postgres"* ]]; then
  : > "$FAKE_OUTAGE_STATE"
fi
if [[ "$*" == *" logs "* ]]; then
  echo '{"event":"web_started"}'
  echo '{"event":"web_stopping"}'
  if [[ -n "${FAKE_DOCKER_SQL_AUDIT_VIOLATION_VERSION:-}" && "$*" == *"a-system-pg-${FAKE_DOCKER_SQL_AUDIT_VIOLATION_VERSION}-"* ]]; then
    echo 'postgres-acceptance-1 | A_SYSTEM_SQL_AUDIT|user=a_system_catalog_reader|db=a_system_test|app=a-system-metadata-capture|pid=42| LOG: statement: SELECT * FROM business.refund'
  else
    echo 'postgres-acceptance-1 | A_SYSTEM_SQL_AUDIT|user=a_system_catalog_reader|db=a_system_test|app=a-system-metadata-capture|pid=42| LOG: statement: SELECT c.oid FROM pg_catalog.pg_class AS c'
  fi
fi
if [[ "$*" == *"RETURNING id"* ]]; then
  echo '42'
  exit 0
fi
if [[ "$*" == *"SELECT status"* && "$*" == *"analysis_job"* ]]; then
  echo 'failed:2'
  exit 0
fi
exit 0
""",
    )
    pip_audit = tools / "pip-audit"
    _executable(
        pip_audit,
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${FAKE_PIP_MODE:-pass}" == network ]]; then
  echo 'network is unreachable' >&2
  exit 2
fi
if [[ "${FAKE_PIP_MODE:-pass}" == fail ]]; then
  echo 'vulnerability found' >&2
  exit 1
fi
while [[ $# -gt 0 ]]; do
  if [[ "$1" == --output ]]; then
    printf '{"dependencies":[]}\n' > "$2"
    exit 0
  fi
  shift
done
exit 2
""",
    )
    npm = tools / "npm"
    _executable(
        npm,
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${FAKE_NPM_MODE:-pass}" == network ]]; then
  echo 'could not resolve registry' >&2
  exit 2
fi
if [[ "${FAKE_NPM_MODE:-pass}" == fail ]]; then
  printf '{"vulnerabilities":{"example":{"severity":"high"}}}\n'
  exit 1
fi
printf '{"vulnerabilities":{}}\n'
""",
    )
    trivy = tools / "trivy"
    _executable(
        trivy,
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${FAKE_TRIVY_MODE:-pass}" == network ]]; then
  echo 'no such host' >&2
  exit 2
fi
if [[ "${FAKE_TRIVY_MODE:-pass}" == fail ]]; then
  echo 'critical vulnerability found' >&2
  exit 1
fi
while [[ $# -gt 0 ]]; do
  if [[ "$1" == --output ]]; then
    printf '{"Results":[]}\n' > "$2"
    exit 0
  fi
  shift
done
exit 2
""",
    )
    curl = tools / "curl"
    _executable(
        curl,
        """#!/usr/bin/env bash
set -euo pipefail
output=''
write_status=false
url="${!#}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output) output="$2"; shift 2 ;;
    --write-out) write_status=true; shift 2 ;;
    *) shift ;;
  esac
done
code=200
body='{"status":"ok"}'
if [[ "$url" == */health/ready && -f "$FAKE_OUTAGE_STATE" ]]; then
  code=503
  body='{"code":"database_not_ready"}'
fi
if [[ -n "$output" ]]; then
  printf '%s\n' "$body" > "$output"
else
  printf '%s\n' "$body"
fi
if [[ "$write_status" == true ]]; then
  printf '%s' "$code"
fi
""",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "A_SYSTEM_REPO_ROOT": str(repository),
            "PIP_AUDIT_BIN": str(pip_audit),
            "NPM_BIN": str(npm),
            "DOCKER_BIN": str(docker),
            "TRIVY_BIN": str(trivy),
            "CURL_BIN": str(curl),
            "A_SYSTEM_RELEASE_IMAGE": "a-system:acceptance",
            "A_SYSTEM_RELEASE_BUILD_DIGEST": "b" * 64,
            "FAKE_DOCKER_LOG": str(root / "docker.log"),
            "FAKE_OUTAGE_STATE": str(root / "outage.state"),
            "A_SYSTEM_OIDC_ISSUER": "https://identity.example.invalid",
            "A_SYSTEM_OIDC_CLIENT_ID": "acceptance",
            "A_SYSTEM_OIDC_REDIRECT_URI": "https://app.example.invalid/auth/callback",
            "A_SYSTEM_ALLOWED_DATABASE_NETWORKS": '["10.0.0.0/8"]',
            "A_SYSTEM_MODEL_BASE_URL": "https://model.example.invalid/v1",
            "A_SYSTEM_MODEL_NAME": "acceptance",
        }
    )
    return repository, environment


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_release_entrypoints_") as directory:
        root = Path(directory)
        sql_audit_contracts = _sql_audit_contract(root)
        repository_decision_contracts = _repository_decision_contract(root)
        release_image_contracts = _release_image_artifact_contract(root)
        repository, environment = _workspace(root)

        supply = environment | {
            "A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR": str(root / "supply-pass")
        }
        _run("verify_supply_chain.sh", supply, 0, "passed")
        supply_summary = json.loads(
            (root / "supply-pass" / "summary.json").read_text(encoding="utf-8")
        )
        if supply_summary.get("build_digest") != "b" * 64:
            raise AssertionError("supply-chain report omitted the scanned image digest")
        _run(
            "verify_supply_chain.sh",
            supply
            | {
                "A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR": str(root / "supply-wrong-image"),
                "FAKE_IMAGE_DIGEST": "c" * 64,
            },
            1,
            "failed",
        )
        _run(
            "verify_supply_chain.sh",
            supply
            | {
                "A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR": str(root / "supply-network"),
                "FAKE_PIP_MODE": "network",
            },
            3,
            "not-run",
        )
        _run(
            "verify_supply_chain.sh",
            supply
            | {
                "A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR": str(root / "supply-failed"),
                "FAKE_PIP_MODE": "fail",
            },
            1,
            "failed",
        )
        _run(
            "verify_supply_chain.sh",
            supply
            | {
                "A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR": str(root / "supply-missing-tool"),
                "TRIVY_BIN": str(root / "missing-trivy"),
            },
            3,
            "not-run",
        )

        matrix = environment | {
            "A_SYSTEM_POSTGRES_MATRIX_REPORT_DIR": str(root / "matrix-pass"),
        }
        _run("verify_postgres_matrix.sh", matrix, 0, "passed")
        matrix_summary = json.loads(
            (root / "matrix-pass" / "summary.json").read_text(encoding="utf-8")
        )
        expected_audits = {
            f"postgres-{version}-sql-audit.json" for version in (14, 15, 16, 17)
        }
        if set(matrix_summary["sql_audit_artifacts"]) != expected_audits:
            raise AssertionError("matrix summary did not include all SQL audit artifacts")
        for artifact in expected_audits:
            audit = json.loads(
                (root / "matrix-pass" / artifact).read_text(encoding="utf-8")
            )
            if (
                audit["status"] != "passed"
                or audit["statement_count"] < 1
                or audit["business_select_count"] != 0
            ):
                raise AssertionError(f"matrix SQL audit did not pass: {audit!r}")
        _run(
            "verify_postgres_matrix.sh",
            matrix
            | {
                "A_SYSTEM_POSTGRES_MATRIX_REPORT_DIR": str(root / "matrix-sql-violation"),
                "FAKE_DOCKER_SQL_AUDIT_VIOLATION_VERSION": "16",
            },
            1,
            "failed",
        )
        _run(
            "verify_postgres_matrix.sh",
            matrix
            | {
                "A_SYSTEM_POSTGRES_MATRIX_REPORT_DIR": str(root / "matrix-failed"),
                "FAKE_DOCKER_FAIL_VERSION": "15",
            },
            1,
            "failed",
        )
        docker_log = Path(environment["FAKE_DOCKER_LOG"]).read_text(encoding="utf-8")
        if "POSTGRES_IMAGE=postgres:15" not in docker_log or docker_log.count(
            " down --volumes"
        ) < 2:
            raise AssertionError("matrix did not preserve failure cleanup semantics")
        _run(
            "verify_postgres_matrix.sh",
            matrix
            | {
                "A_SYSTEM_POSTGRES_MATRIX_REPORT_DIR": str(root / "matrix-network"),
                "FAKE_DOCKER_NETWORK_VERSION": "14",
            },
            3,
            "not-run",
        )

        compose = environment | {
            "A_SYSTEM_COMPOSE_REPORT_DIR": str(root / "compose-pass")
        }
        _run("verify_compose_operational.sh", compose, 0, "passed")
        missing_environment = compose.copy()
        missing_environment.pop("A_SYSTEM_OIDC_ISSUER")
        missing_environment["A_SYSTEM_COMPOSE_REPORT_DIR"] = str(root / "compose-not-run")
        _run("verify_compose_operational.sh", missing_environment, 3, "not-run")
        _run(
            "verify_compose_operational.sh",
            compose
            | {
                "A_SYSTEM_COMPOSE_REPORT_DIR": str(root / "compose-failed"),
                "FAKE_DOCKER_UP_FAIL": "1",
                "FAKE_OUTAGE_STATE": str(root / "compose-failed-outage.state"),
            },
            1,
            "failed",
        )
        if not (repository / "deploy" / "compose.yaml").is_file():
            raise AssertionError("acceptance workspace was unexpectedly modified")

    repository_workflow = (REPOSITORY_ROOT / ".github/workflows/acceptance.yml").read_text(
        encoding="utf-8"
    )
    release_workflow = (REPOSITORY_ROOT / ".github/workflows/release-gate.yml").read_text(
        encoding="utf-8"
    )
    producer_workflow = (
        REPOSITORY_ROOT / ".github/workflows/release-evidence.yml"
    ).read_text(encoding="utf-8")
    runtime_evidence_workflow = (
        REPOSITORY_ROOT / ".github/workflows/runtime-evidence.yml"
    ).read_text(encoding="utf-8")
    evidence_assembler = (
        REPOSITORY_ROOT / "scripts/assemble_release_evidence.py"
    ).read_text(encoding="utf-8")
    deployment_entrypoint = (
        REPOSITORY_ROOT / "scripts/deploy_release_candidate.sh"
    ).read_text(encoding="utf-8")
    production_compose = (REPOSITORY_ROOT / "deploy/compose.yaml").read_text(encoding="utf-8")
    verify_entrypoint = (REPOSITORY_ROOT / "scripts/verify.sh").read_text(encoding="utf-8")
    if not repository_workflow.startswith("name: repository-acceptance\n"):
        raise AssertionError("daily workflow must not claim to be a production release gate")
    postgres_workflow_markers = {
        "postgres-catalog-scenarios:",
        "- name: Audit metadata capture SQL",
        "python3 scripts/audit_postgres_sql.py",
        "--log postgres-${{ matrix.postgres-version }}-acceptance.log",
        "--output postgres-${{ matrix.postgres-version }}-sql-audit.json",
        "postgres-${{ matrix.postgres-version }}-sql-audit.json",
    }
    workflow_lines = {line.strip() for line in repository_workflow.splitlines()}
    missing_postgres_markers = postgres_workflow_markers - workflow_lines
    if missing_postgres_markers:
        raise AssertionError(
            f"daily PostgreSQL matrix does not enforce SQL audit: {missing_postgres_markers!r}"
        )
    repository_gate_markers = {
        "python scripts/write_ci_gate_report.py --gate G01",
        "python ../scripts/write_ci_gate_report.py --gate G02",
        "python scripts/write_ci_gate_report.py --gate G03",
        "python scripts/write_ci_gate_report.py --gate G04",
        "python scripts/write_ci_gate_report.py --gate G05",
        "python scripts/write_ci_gate_report.py --gate G06",
        "python scripts/write_ci_gate_report.py --gate G07",
        "python scripts/write_ci_gate_report.py --gate G08",
        "postgres-catalog-decision:",
        "name: repository-gate-evidence",
        "path: build/gate-evidence",
        "candidate_ref:",
        "Preserve the formal release candidate image",
        "name: release-candidate-image",
        "needs: supply-chain",
        "Verify and load the formal release candidate image",
        "docker compose up --no-build --wait --wait-timeout 180",
    }
    missing_repository_gate_markers = {
        marker for marker in repository_gate_markers if marker not in repository_workflow
    }
    if missing_repository_gate_markers:
        raise AssertionError(
            "daily workflow does not publish structured gate decisions: "
            f"{missing_repository_gate_markers!r}"
        )
    daily_regression_markers = {
        '"$REPO_ROOT/scripts/verify.sh" static',
        '"$REPO_ROOT/scripts/verify.sh" backend',
        '"$REPO_ROOT/scripts/verify.sh" e2e',
    }
    missing_daily_markers = sorted(
        marker for marker in daily_regression_markers if marker not in verify_entrypoint
    )
    if missing_daily_markers:
        raise AssertionError(
            f"daily all entrypoint omits required regression gates: {missing_daily_markers}"
        )
    release_markers = {
        "name: production-release-gate",
        "candidate_ref:",
        "evidence_run_id:",
        "evidence_artifact:",
        "manifest_path:",
        "trusted release manifest is missing",
        "evidence_artifact must be production-release-evidence",
        'if run.get("path") != ".github/workflows/release-evidence.yml":',
        "name: production-release-evidence",
        "./scripts/verify.sh release \"$manifest\"",
        "Verify and load the exact deployable image",
        "release-input/candidate-image/release-image.json",
        "--source-revision \"$CANDIDATE_REF\" --build-digest \"$build_digest\" --load",
        "test \"$(git rev-parse HEAD)\" = \"$CANDIDATE_REF\"",
    }
    missing_markers = sorted(
        marker for marker in release_markers if marker not in release_workflow
    )
    if missing_markers:
        raise AssertionError(f"production release workflow is fail-open: {missing_markers}")
    producer_markers = {
        "name: release-evidence-producer",
        "repository_run_id:",
        "runtime_run_id:",
        "model_config_hash:",
        "Verify the two automatic evidence runs",
        'run.get("path") != workflow',
        "./scripts/verify.sh release-init build/release-workspace/release-status.json",
        "python scripts/assemble_release_evidence.py",
        "--repository-evidence build/source/repository",
        "--runtime-evidence build/source/runtime",
        "name: production-release-evidence",
        "Download and verify the immutable candidate image",
        'python-version: "3.12.12"',
        "scripts/release_image_artifact.py verify",
        "gh run download \"$REPOSITORY_RUN_ID\" --name release-candidate-image",
        'repository_artifacts=(',
        'runtime_artifacts=(model-rubric-evidence performance-evidence)',
    }
    missing_producer_markers = sorted(
        marker for marker in producer_markers if marker not in producer_workflow
    )
    if missing_producer_markers:
        raise AssertionError(
            f"release evidence producer chain is incomplete: {missing_producer_markers}"
        )
    if "docker build" in producer_workflow:
        raise AssertionError("release evidence producer rebuilt the frozen candidate image")
    assembler_markers = {
        '"kind": "automated-gate-attestation"',
        '"producer_workflow": ".github/workflows/release-evidence.yml"',
        'source_workflow=".github/workflows/acceptance.yml"',
        'source_workflow=".github/workflows/runtime-evidence.yml"',
        'source_artifact="performance-evidence"',
        "package(",
        "verify_package(",
    }
    missing_assembler = {
        marker for marker in assembler_markers if marker not in evidence_assembler
    }
    if missing_assembler:
        raise AssertionError(f"automatic evidence assembler is incomplete: {missing_assembler}")
    runtime_evidence_markers = {
        "name: runtime-evidence",
        "runs-on: [self-hosted, linux]",
        "candidate_ref:",
        "build_digest:",
        "repository_run_id:",
        "model_config_hash:",
        'test "$GITHUB_SHA" = "$CANDIDATE_REF"',
        'test "$(git rev-parse HEAD)" = "$CANDIDATE_REF"',
        "name: release-candidate-image",
        "Verify and load the immutable candidate image",
        "scripts/release_image_artifact.py verify",
        "MODEL_RUBRIC_API_KEY: ${{ secrets.MODEL_RUBRIC_API_KEY }}",
        'A_SYSTEM_MODEL_TIMEOUT_SECONDS: "600"',
        'A_SYSTEM_MODEL_MAX_INPUT_TOKENS: "1000000"',
        "PERFORMANCE_METADATA_JSON: ${{ secrets.PERFORMANCE_METADATA_JSON }}",
        "PERFORMANCE_CONFIG_JSON: ${{ secrets.PERFORMANCE_CONFIG_JSON }}",
        '"performance model runtime differs from model_config_hash"',
        'test -n "$MODEL_RUBRIC_API_KEY"',
        'test -n "$PERFORMANCE_METADATA_JSON"',
        'report.get("configuration_sha256") != os.environ["MODEL_CONFIG_HASH"]',
        'config.get("model_config_hash") != os.environ["MODEL_CONFIG_HASH"]',
        'metadata.get("model_config_hash") != os.environ["MODEL_CONFIG_HASH"]',
        "--scenario all",
        "--runner scripts/production_performance_runner.py",
        "name: model-rubric-evidence",
        "name: performance-evidence",
        "if-no-files-found: error",
    }
    missing_runtime_evidence = {
        marker
        for marker in runtime_evidence_markers
        if marker not in runtime_evidence_workflow
    }
    if missing_runtime_evidence:
        raise AssertionError(
            "runtime evidence workflow is incomplete: "
            f"{missing_runtime_evidence}"
        )
    for retired_gate in ("G10", "G12"):
        if retired_gate in producer_workflow or retired_gate in evidence_assembler:
            raise AssertionError(f"retired approval gate remains in workflows: {retired_gate}")
    for workflow in (producer_workflow, release_workflow, runtime_evidence_workflow):
        if "environment: production-release" in workflow:
            raise AssertionError("automatic release workflow must not require a review environment")
    deployment_markers = {
        "release_manifest_producer.py",
        "verify-package",
        "--no-build --wait --wait-timeout 180",
        'actual="$($DOCKER_BIN image inspect --format \'{{.Id}}\' "$image_id")"',
    }
    if any(marker not in deployment_entrypoint for marker in deployment_markers):
        raise AssertionError("frozen release deployment entrypoint is incomplete")
    if production_compose.count("image: ${A_SYSTEM_APP_IMAGE:-a-system:local}") != 3:
        raise AssertionError("production Compose does not inject one frozen application image")
    for workflow in (
        repository_workflow,
        producer_workflow,
        release_workflow,
        runtime_evidence_workflow,
    ):
        for line in workflow.splitlines():
            if "uses: actions/" in line:
                reference = line.split("@", 1)[-1].split("#", 1)[0].strip()
                if len(reference) != 40 or any(character not in "0123456789abcdef" for character in reference):
                    raise AssertionError(f"GitHub Action is not commit-pinned: {line.strip()}")
    setup_python_uses = sum(
        workflow.count("uses: actions/setup-python@")
        for workflow in (
            repository_workflow,
            producer_workflow,
            release_workflow,
            runtime_evidence_workflow,
        )
    )
    pinned_python_versions = sum(
        workflow.count('python-version: "3.12.12"')
        for workflow in (
            repository_workflow,
            producer_workflow,
            release_workflow,
            runtime_evidence_workflow,
        )
    )
    if pinned_python_versions != setup_python_uses:
        raise AssertionError(
            "every setup-python step must pin the same full Python patch version as the runtime"
        )

    print(
        json.dumps(
            {
                "entrypoint_scenarios": 11,
                "passed": 3,
                "failed_fail_closed": 4,
                "not_run_exit_3": 4,
                "daily_entrypoint_contracts": 1,
                "workflow_contracts": 4,
                "sql_audit_contracts": sql_audit_contracts,
                "repository_decision_contracts": repository_decision_contracts,
                "release_image_contracts": release_image_contracts,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
