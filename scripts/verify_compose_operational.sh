#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="${A_SYSTEM_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
REPORT_ROOT="${A_SYSTEM_COMPOSE_REPORT_DIR:-$REPO_ROOT/build/compose-operational}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
CURL_BIN="${CURL_BIN:-curl}"
BASE_URL="${A_SYSTEM_COMPOSE_BASE_URL:-http://127.0.0.1:8000}"
COMPOSE_FILE="$REPO_ROOT/deploy/compose.yaml"
PROJECT_NAME="a-system-operational-$$"
STARTED=false
START_MODE=(--build)
if [[ -n "${A_SYSTEM_APP_IMAGE:-}" ]]; then
  START_MODE=(--no-build)
fi

emit() {
  local status="$1"
  local reason="$2"
  mkdir -p "$REPORT_ROOT"
  printf '{"gate":"G05","status":"%s","reason":"%s"}\n' "$status" "$reason" \
    | tee "$REPORT_ROOT/summary.json"
}

cleanup() {
  if [[ "$STARTED" == true ]]; then
    "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" logs --no-color \
      >"$REPORT_ROOT/compose.log" 2>&1 || true
    "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" down \
      --volumes --remove-orphans >>"$REPORT_ROOT/cleanup.log" 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

is_external_failure() {
  grep -Eiq 'network is unreachable|temporary failure|timed out|tls handshake timeout|no such host|could not resolve|connection reset|context deadline exceeded|failed to (download|fetch)|unable to download|unexpected eof|ENETUNREACH|EAI_AGAIN|ECONNREFUSED|ETIMEDOUT|registry.*connection refused|cannot connect to the docker daemon|permission denied.*docker|unknown flag.*wait' "$1"
}

for tool in "$DOCKER_BIN" "$CURL_BIN"; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    emit "not-run" "required external tool is unavailable"
    exit 3
  fi
done
for variable in \
  A_SYSTEM_OIDC_ISSUER A_SYSTEM_OIDC_CLIENT_ID A_SYSTEM_OIDC_REDIRECT_URI \
  A_SYSTEM_ALLOWED_DATABASE_NETWORKS A_SYSTEM_MODEL_BASE_URL A_SYSTEM_MODEL_NAME; do
  if [[ -z "${!variable:-}" ]]; then
    emit "not-run" "required production environment is not configured"
    exit 3
  fi
done
for secret in postgres_password.txt database_url.txt oidc_client_secret.txt session_secret.txt model_api_key.txt; do
  if [[ ! -s "$REPO_ROOT/deploy/secrets/$secret" ]]; then
    emit "not-run" "required production secret file is unavailable"
    exit 3
  fi
done
if [[ ! -f "$REPO_ROOT/deploy/secrets/database_credentials.env" ]]; then
  emit "not-run" "database credential environment file is unavailable"
  exit 3
fi
if [[ ! -f "$COMPOSE_FILE" ]]; then
  emit "failed" "production Compose file is missing"
  exit 1
fi
mkdir -p "$REPORT_ROOT"
if ! "$DOCKER_BIN" info >"$REPORT_ROOT/docker-info.log" 2>&1 || \
  ! "$DOCKER_BIN" compose version >"$REPORT_ROOT/compose-version.log" 2>&1; then
  emit "not-run" "Docker daemon or Compose plugin is unavailable"
  exit 3
fi

STARTED=true
if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" up \
  "${START_MODE[@]}" --wait --wait-timeout 180 >"$REPORT_ROOT/startup.log" 2>&1; then
  if is_external_failure "$REPORT_ROOT/startup.log"; then
    emit "not-run" "container image or build dependency is unreachable"
    exit 3
  fi
  emit "failed" "production Compose topology failed to start"
  exit 1
fi
if [[ -n "${A_SYSTEM_RELEASE_BUILD_DIGEST:-}" ]]; then
  expected="sha256:${A_SYSTEM_RELEASE_BUILD_DIGEST#sha256:}"
  for service in migrate web worker; do
    image_id="$($DOCKER_BIN compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" images -q "$service")"
    actual="$($DOCKER_BIN image inspect --format '{{.Id}}' "$image_id")"
    if [[ "$actual" != "$expected" ]]; then
      emit "failed" "$service did not run the frozen release candidate"
      exit 1
    fi
  done
fi
if ! "$CURL_BIN" --fail --silent --show-error "$BASE_URL/health/live" \
  >"$REPORT_ROOT/live.json" || \
  ! "$CURL_BIN" --fail --silent --show-error "$BASE_URL/health/ready" \
  >"$REPORT_ROOT/ready.json"; then
  emit "failed" "live or ready endpoint failed before fault injection"
  exit 1
fi

# Prove that a replacement production worker reclaims an abandoned running job.
if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" kill -s KILL worker \
  >"$REPORT_ROOT/worker-kill.log" 2>&1; then
  emit "failed" "Worker container could not be terminated for recovery injection"
  exit 1
fi
RECOVERY_JOB_ID="$($DOCKER_BIN compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" exec -T postgres \
  psql --no-psqlrc -U a_system -d a_system --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  --quiet \
  -c "WITH created_project AS (
        INSERT INTO meta.project
          (slug, name, default_view, retention_count, config_revision)
        VALUES ('compose-recovery-$PROJECT_NAME', 'Compose Worker Recovery', 'data', 20, 1)
        RETURNING id
      ), created_state AS (
        INSERT INTO meta.project_state (project_id)
        SELECT id FROM created_project
        RETURNING project_id
      )
      INSERT INTO meta.analysis_job
        (project_id, job_kind, status, priority, idempotency_key, progress, attempt,
         lease_owner, lease_until, cancel_requested, created_by, started_at)
      SELECT project_id, 'analyze', 'running', 100, 'compose-worker-recovery', '{}', 1,
             'terminated-worker-container', now() - interval '1 second', false,
             'compose-operational', now()
      FROM created_state
      RETURNING id" | tr -d '[:space:]')"
if [[ ! "$RECOVERY_JOB_ID" =~ ^[0-9]+$ ]]; then
  emit "failed" "Worker recovery job could not be staged"
  exit 1
fi
if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" up -d worker \
  >"$REPORT_ROOT/worker-restart.log" 2>&1; then
  emit "failed" "Replacement Worker container could not start"
  exit 1
fi
recovery_status=""
for _attempt in $(seq 1 30); do
  recovery_status="$($DOCKER_BIN compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" exec -T postgres \
    psql --no-psqlrc -U a_system -d a_system --tuples-only --no-align --quiet \
    -c "SELECT status || ':' || attempt FROM meta.analysis_job WHERE id = $RECOVERY_JOB_ID" \
    2>/dev/null | tr -d '[:space:]' || true)"
  if [[ "$recovery_status" =~ ^(succeeded|failed):2$ ]]; then
    break
  fi
  sleep 1
done
if [[ ! "$recovery_status" =~ ^(succeeded|failed):2$ ]]; then
  emit "failed" "Replacement Worker did not reclaim the abandoned job"
  exit 1
fi
printf '{"job_id":%s,"result":"%s"}\n' "$RECOVERY_JOB_ID" "$recovery_status" \
  >"$REPORT_ROOT/worker-recovery.json"

if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" stop postgres \
  >"$REPORT_ROOT/postgres-stop.log" 2>&1; then
  emit "failed" "PostgreSQL container could not be stopped"
  exit 1
fi

status=000
for _attempt in $(seq 1 20); do
  status="$($CURL_BIN --silent --output "$REPORT_ROOT/ready-outage.json" \
    --write-out '%{http_code}' "$BASE_URL/health/ready" || true)"
  if [[ "$status" == 503 ]]; then
    break
  fi
  sleep 1
done
if [[ "$status" != 503 ]] || \
  ! grep -q '"code":"database_not_ready"' "$REPORT_ROOT/ready-outage.json"; then
  emit "failed" "ready endpoint did not report database_not_ready"
  exit 1
fi
if ! "$CURL_BIN" --fail --silent --show-error "$BASE_URL/health/live" \
  >"$REPORT_ROOT/live-during-outage.json"; then
  emit "failed" "live endpoint failed during database outage"
  exit 1
fi
if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" stop --timeout 30 web \
  >"$REPORT_ROOT/web-stop.log" 2>&1; then
  emit "failed" "Web container did not stop within the grace period"
  exit 1
fi
if ! "$DOCKER_BIN" compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE" logs --no-color web \
  >"$REPORT_ROOT/web.log" 2>&1 || \
  ! grep -q '"event":"web_stopping"' "$REPORT_ROOT/web.log"; then
  emit "failed" "graceful Web shutdown evidence is missing"
  exit 1
fi

emit "passed" "production Compose health, Worker recovery, outage, and SIGTERM scenario passed"
