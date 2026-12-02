#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_ROOT="$REPO_ROOT/frontend"

not_run() {
  echo "not-run: $*" >&2
  exit 3
}

find_python() {
  local candidate
  for candidate in \
    "${A_SYSTEM_PYTHON_BIN:-}" \
    "$REPO_ROOT/.venv/bin/python" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "$candidate" && -x "$candidate" ]] && \
       "$candidate" -c 'import fastapi, sqlalchemy, uvicorn' >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return
    fi
  done
  return 1
}

command -v node >/dev/null 2>&1 || not_run "Node.js is not installed"
command -v npm >/dev/null 2>&1 || not_run "npm is not installed"
command -v curl >/dev/null 2>&1 || not_run "curl is not installed"
command -v git >/dev/null 2>&1 || not_run "git is not installed"

[[ "$(node --version)" =~ ^v20\.19\. ]] || not_run "Node 20.19.x is required"
[[ "$(npm --version)" == "10.8.2" ]] || not_run "npm 10.8.2 is required"
[[ -f "$FRONTEND_ROOT/package-lock.json" ]] || not_run "frontend/package-lock.json is missing"
[[ -x "$FRONTEND_ROOT/node_modules/.bin/vite" ]] || not_run "frontend dependencies are not installed; run npm ci"
[[ -x "$FRONTEND_ROOT/node_modules/.bin/playwright" ]] || not_run "Playwright is not installed; run npm ci"

PYTHON_BIN="$(find_python)" || not_run "Python backend dependencies are not installed"
export PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"

BROWSER_PATH="${A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH:-}"
if [[ -z "$BROWSER_PATH" ]]; then
  BROWSER_PATH="$(
    cd "$FRONTEND_ROOT"
    node -e "const { chromium } = require('@playwright/test'); process.stdout.write(chromium.executablePath())"
  )" || not_run "Playwright Chromium cannot be resolved"
fi
if [[ ! -x "$BROWSER_PATH" ]]; then
  for candidate in \
    "$(command -v google-chrome 2>/dev/null || true)" \
    "$(command -v chromium 2>/dev/null || true)" \
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      BROWSER_PATH="$candidate"
      break
    fi
  done
fi
[[ -x "$BROWSER_PATH" ]] || not_run "Chromium or Chrome is not installed"
export A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH="$BROWSER_PATH"

RUN_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/a-system-frontend-real-api.XXXXXX")"
EVIDENCE_ROOT="$FRONTEND_ROOT/test-results/real-api"
FASTAPI_LOG="$EVIDENCE_ROOT/fastapi.log"
WORKER_LOG="$EVIDENCE_ROOT/worker.log"
WEB_PID=""
WORKER_PID=""
cleanup() {
  if [[ -n "$WORKER_PID" ]] && kill -0 "$WORKER_PID" >/dev/null 2>&1; then
    kill "$WORKER_PID" >/dev/null 2>&1 || true
    wait "$WORKER_PID" >/dev/null 2>&1 || true
  fi
  if [[ -n "$WEB_PID" ]] && kill -0 "$WEB_PID" >/dev/null 2>&1; then
    kill "$WEB_PID" >/dev/null 2>&1 || true
    wait "$WEB_PID" >/dev/null 2>&1 || true
  fi
  rm -rf "$RUN_ROOT"
}
trap cleanup EXIT INT TERM

printf '%s' 'acceptance-oidc-client-secret' > "$RUN_ROOT/oidc_client_secret.txt"
printf '%s' 'acceptance-session-secret-at-least-32-bytes' > "$RUN_ROOT/session_secret.txt"

REPOSITORY_PATH="$RUN_ROOT/refund-service"
cp -R "$REPO_ROOT/fixtures/java-spring-mybatis" "$REPOSITORY_PATH"
git -C "$REPOSITORY_PATH" init -b main >/dev/null
git -C "$REPOSITORY_PATH" config user.name 'A System Frontend Acceptance'
git -C "$REPOSITORY_PATH" config user.email 'frontend-acceptance@example.invalid'
git -C "$REPOSITORY_PATH" add .
git -C "$REPOSITORY_PATH" commit -m 'frontend real API fixture' >/dev/null

export A_SYSTEM_ENVIRONMENT=testing
export A_SYSTEM_DATABASE_URL="sqlite:///$RUN_ROOT/real-api.sqlite3"
export A_SYSTEM_ARTIFACT_ROOT="$RUN_ROOT/artifacts"
export A_SYSTEM_FRONTEND_ROOT="$FRONTEND_ROOT/dist"
export A_SYSTEM_ALLOWED_REPOSITORY_ROOTS="[\"$RUN_ROOT\"]"
export A_SYSTEM_AUTH_MODE=oidc
export A_SYSTEM_AUTO_CREATE_SCHEMA=true
export A_SYSTEM_WORKER_POLL_SECONDS=0.1
export A_SYSTEM_OIDC_ISSUER=https://identity.acceptance.invalid
export A_SYSTEM_OIDC_CLIENT_ID=a-system-frontend-acceptance
export A_SYSTEM_OIDC_REDIRECT_URI=https://a-system.acceptance.invalid/auth/callback
export A_SYSTEM_OIDC_CLIENT_SECRET_FILE="$RUN_ROOT/oidc_client_secret.txt"
export A_SYSTEM_SESSION_SECRET_FILE="$RUN_ROOT/session_secret.txt"
export A_SYSTEM_OIDC_ADMIN_SUBJECTS=frontend-acceptance-admin

export A_SYSTEM_REAL_API_SESSION_TOKEN="$($PYTHON_BIN -c \
  "from a_system.oidc import encode_session; print(encode_session(subject='frontend-acceptance-admin', name='Frontend Acceptance', role='admin'))")"
export A_SYSTEM_REAL_API_CSRF_TOKEN=frontend-acceptance-csrf-token
export A_SYSTEM_REAL_API_REPOSITORY_PATH="$REPOSITORY_PATH"

(
  cd "$FRONTEND_ROOT"
  npm run build
)
mkdir -p "$EVIDENCE_ROOT"
mkdir -p "$FRONTEND_ROOT/test-results/G02"
"$BROWSER_PATH" --version > "$FRONTEND_ROOT/test-results/G02/browser-version.txt"

PORT="$($PYTHON_BIN -c \
  'import socket; sock = socket.socket(); sock.bind(("127.0.0.1", 0)); print(sock.getsockname()[1]); sock.close()')"
export A_SYSTEM_REAL_API_BASE_URL="http://127.0.0.1:$PORT"

"$PYTHON_BIN" -m uvicorn a_system.main:app \
  --host 127.0.0.1 \
  --port "$PORT" \
  > "$FASTAPI_LOG" 2>&1 &
WEB_PID=$!

ready=false
for _attempt in {1..40}; do
  if curl --fail --silent "$A_SYSTEM_REAL_API_BASE_URL/health/ready" >/dev/null; then
    ready=true
    break
  fi
  if ! kill -0 "$WEB_PID" >/dev/null 2>&1; then
    sed -n '1,200p' "$FASTAPI_LOG" >&2
    echo "failed: FastAPI exited before becoming ready" >&2
    exit 1
  fi
  sleep 0.25
done
if [[ "$ready" != true ]]; then
  sed -n '1,200p' "$FASTAPI_LOG" >&2
  echo "failed: FastAPI did not become ready" >&2
  exit 1
fi

"$PYTHON_BIN" -m a_system.worker > "$WORKER_LOG" 2>&1 &
WORKER_PID=$!

(
  cd "$FRONTEND_ROOT"
  ./node_modules/.bin/playwright test --config=playwright.real-api.config.ts
)

