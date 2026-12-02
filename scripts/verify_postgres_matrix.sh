#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="${A_SYSTEM_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPORT_ROOT="${A_SYSTEM_POSTGRES_MATRIX_REPORT_DIR:-$REPO_ROOT/build/postgres-matrix}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || true)}"
VERSIONS="14 15 16 17"
COMPOSE_FILE="$REPO_ROOT/deploy/compose.postgres-test.yaml"
AUDIT_SCRIPT="$SCRIPT_ROOT/audit_postgres_sql.py"
CURRENT_PROJECT=""
AUDIT_ARTIFACTS=""

emit() {
  local status="$1"
  local reason="$2"
  mkdir -p "$REPORT_ROOT"
  printf '{"gate":"G03","status":"%s","reason":"%s","sql_audit_artifacts":[%s]}\n' \
    "$status" "$reason" "$AUDIT_ARTIFACTS" \
    | tee "$REPORT_ROOT/summary.json"
}

record_audit() {
  local artifact="$1"
  if [[ -n "$AUDIT_ARTIFACTS" ]]; then
    AUDIT_ARTIFACTS+=","
  fi
  AUDIT_ARTIFACTS+="\"$artifact\""
}

cleanup() {
  if [[ -n "$CURRENT_PROJECT" ]]; then
    "$DOCKER_BIN" compose -p "$CURRENT_PROJECT" -f "$COMPOSE_FILE" down --volumes \
      >>"$REPORT_ROOT/cleanup.log" 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

is_external_failure() {
  grep -Eiq 'network is unreachable|temporary failure|timed out|tls handshake timeout|no such host|could not resolve|connection reset|context deadline exceeded|failed to (download|fetch)|unable to download|unexpected eof|ENETUNREACH|EAI_AGAIN|ECONNREFUSED|ETIMEDOUT|registry.*connection refused|cannot connect to the docker daemon|permission denied.*docker' "$1"
}

if ! command -v "$DOCKER_BIN" >/dev/null 2>&1; then
  emit "not-run" "Docker CLI is unavailable"
  exit 3
fi
if [[ ! -f "$COMPOSE_FILE" ]]; then
  emit "failed" "PostgreSQL matrix Compose file is missing"
  exit 1
fi
if [[ -z "$PYTHON_BIN" || ! -f "$AUDIT_SCRIPT" ]]; then
  emit "failed" "PostgreSQL SQL audit tool is unavailable"
  exit 1
fi
mkdir -p "$REPORT_ROOT"
if ! "$DOCKER_BIN" info >"$REPORT_ROOT/docker-info.log" 2>&1 || \
  ! "$DOCKER_BIN" compose version >"$REPORT_ROOT/compose-version.log" 2>&1; then
  emit "not-run" "Docker daemon or Compose plugin is unavailable"
  exit 3
fi

for version in $VERSIONS; do
  if [[ ! "$version" =~ ^(14|15|16|17)$ ]]; then
    emit "failed" "unsupported PostgreSQL matrix version"
    exit 1
  fi
  CURRENT_PROJECT="a-system-pg-${version}-$$"
  log="$REPORT_ROOT/postgres-${version}.log"
  if POSTGRES_IMAGE="postgres:${version}" "$DOCKER_BIN" compose \
    -p "$CURRENT_PROJECT" -f "$COMPOSE_FILE" up \
    --build --abort-on-container-exit --exit-code-from acceptance >"$log" 2>&1; then
    result=0
  else
    result=$?
  fi
  "$DOCKER_BIN" compose -p "$CURRENT_PROJECT" -f "$COMPOSE_FILE" logs --no-color \
    >>"$log" 2>&1 || true
  audit_result=0
  audit_name="postgres-${version}-sql-audit.json"
  if [[ "$result" -eq 0 ]]; then
    if "$PYTHON_BIN" "$AUDIT_SCRIPT" \
      --log "$log" \
      --output "$REPORT_ROOT/$audit_name" \
      --postgres-version "$version" >>"$log" 2>&1; then
      audit_result=0
    else
      audit_result=$?
    fi
    record_audit "$audit_name"
  fi
  "$DOCKER_BIN" compose -p "$CURRENT_PROJECT" -f "$COMPOSE_FILE" down --volumes \
    >>"$log" 2>&1 || true
  CURRENT_PROJECT=""
  if [[ "$result" -ne 0 ]]; then
    if is_external_failure "$log"; then
      emit "not-run" "PostgreSQL image or build dependency is unreachable"
      exit 3
    fi
    emit "failed" "PostgreSQL ${version} scenario failed"
    exit 1
  fi
  if [[ "$audit_result" -ne 0 ]]; then
    emit "failed" "PostgreSQL ${version} metadata SQL audit failed"
    exit 1
  fi
done

emit "passed" "PostgreSQL 14-17 matrix and metadata SQL audit passed"
