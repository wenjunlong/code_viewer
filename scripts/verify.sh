#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-all}"

find_python() {
  if [[ -x "$REPO_ROOT/.venv/bin/python" ]] && \
     "$REPO_ROOT/.venv/bin/python" -c 'import fastapi, sqlalchemy, pytest' >/dev/null 2>&1; then
    printf '%s\n' "$REPO_ROOT/.venv/bin/python"
    return
  fi
  if python3 -c 'import fastapi, sqlalchemy, pytest' >/dev/null 2>&1; then
    command -v python3
    return
  fi
  local conda_python="/Users/wenjunlong/miniconda3/bin/python3.13"
  if [[ -x "$conda_python" ]] && \
     "$conda_python" -c 'import fastapi, sqlalchemy, pytest' >/dev/null 2>&1; then
    printf '%s\n' "$conda_python"
    return
  fi
  echo "No Python with the backend dependencies is available." >&2
  exit 2
}

case "$MODE" in
  supply-chain|postgres-matrix|compose-operational|e2e|all)
    PYTHON_BIN=""
    ;;
  *)
    PYTHON_BIN="$(find_python)"
    ;;
esac
export PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"

frontend_preflight() {
  if [[ ! -f "$REPO_ROOT/frontend/package-lock.json" ]]; then
    echo "not-run: frontend/package-lock.json is missing" >&2
    return 3
  fi
  if ! command -v node >/dev/null 2>&1 || [[ "$(node --version)" != "v20.19.6" ]]; then
    echo "not-run: Node 20.19.6 is required" >&2
    return 3
  fi
  if ! command -v npm >/dev/null 2>&1 || [[ "$(npm --version)" != "10.8.2" ]]; then
    echo "not-run: npm 10.8.2 is required" >&2
    return 3
  fi
  if [[ ! -x "$REPO_ROOT/frontend/node_modules/.bin/vite" ]] || \
     [[ ! -x "$REPO_ROOT/frontend/node_modules/.bin/playwright" ]]; then
    echo "not-run: frontend dependencies are not installed; run npm ci in frontend" >&2
    return 3
  fi
  if [[ -z "${A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH:-}" ]]; then
    local browser_candidate
    for browser_candidate in \
      "$(command -v google-chrome 2>/dev/null || true)" \
      "$(command -v chromium 2>/dev/null || true)" \
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
      if [[ -n "$browser_candidate" && -x "$browser_candidate" ]]; then
        export A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH="$browser_candidate"
        break
      fi
    done
  fi
  if [[ -z "${A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH:-}" ]] || \
     [[ ! -x "$A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH" ]]; then
    echo "not-run: Chromium or Google Chrome is required" >&2
    return 3
  fi
}

case "$MODE" in
  unit|static)
    "$PYTHON_BIN" -m compileall -q "$REPO_ROOT/backend/a_system"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/verify_openapi.py"
    if ! command -v ruff >/dev/null 2>&1; then
      echo "not-run: ruff is required for the static release gate" >&2
      exit 3
    fi
    ruff check "$REPO_ROOT/backend" "$REPO_ROOT/migrations" "$REPO_ROOT/scripts"
    ;;
  integration)
    "$PYTHON_BIN" -m pytest \
      "$REPO_ROOT/backend/tests/test_acceptance_workflow.py" \
      "$REPO_ROOT/backend/tests/test_oidc_flow.py"
    ;;
  backend)
    "$PYTHON_BIN" -m compileall -q "$REPO_ROOT/backend/a_system"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/verify_openapi.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/verify_fixture.py"
    "$PYTHON_BIN" -m pytest -q "$REPO_ROOT/backend/tests"
    ;;
  postgres)
    "$REPO_ROOT/scripts/verify_postgres.sh"
    ;;
  fixtures)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/verify_fixture.py"
    "$PYTHON_BIN" -m pytest \
      "$REPO_ROOT/backend/tests/test_release_gate_deterministic_chain.py" \
      "$REPO_ROOT/backend/tests/test_fixture_version_sequence.py"
    ;;
  e2e)
    frontend_preflight
    if [[ ! -d "$REPO_ROOT/frontend/tests" ]]; then
      echo "not-run: Playwright browser suite has not been implemented" >&2
      exit 3
    fi
    (cd "$REPO_ROOT/frontend" && CI=1 npm run typecheck && CI=1 npm run build && CI=1 npm run test:e2e:ci)
    ;;
  performance)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_smoke.py"
    ;;
  performance-external)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_smoke.py" --external
    ;;
  performance-contract)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_benchmark_acceptance.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_environment_acceptance.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/local_compose_performance_probe_acceptance.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/local_performance_workspace_acceptance.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_acceptance_contract.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/production_performance_runner_acceptance.py"
    ;;
  performance-benchmark)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_benchmark_acceptance.py"
    ;;
  performance-acceptance)
    shift
    "$PYTHON_BIN" "$REPO_ROOT/scripts/performance_acceptance.py" "$@"
    ;;
  reliability)
    "$PYTHON_BIN" -m pytest \
      "$REPO_ROOT/backend/tests/test_reliability_security_gate.py" \
      "$REPO_ROOT/backend/tests/test_oidc_flow.py"
    "$PYTHON_BIN" "$REPO_ROOT/scripts/update_cycle_gate.py"
    ;;
  operational)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/operational_gate.py"
    ;;
  backup)
    PYTHON_BIN="$PYTHON_BIN" "$REPO_ROOT/scripts/verify_backup.sh"
    ;;
  model)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/model_rubric_gate.py"
    ;;
  release)
    if [[ $# -ne 2 ]]; then
      echo "Usage: $0 release <release-status.json>" >&2
      exit 2
    fi
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_status.py" "$2"
    ;;
  release-scenario)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_status_acceptance.py"
    ;;
  release-init)
    if [[ $# -ne 2 ]]; then
      echo "Usage: $0 release-init <release-status.json>" >&2
      exit 2
    fi
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_status_init.py" "$2"
    ;;
  release-init-scenario)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_status_init_acceptance.py"
    ;;
  release-update)
    shift
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_manifest_producer.py" update "$@"
    ;;
  release-package)
    if [[ $# -ne 4 ]]; then
      echo "Usage: $0 release-package <release-status.json> <output-directory> <release-image-descriptor>" >&2
      exit 2
    fi
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_manifest_producer.py" package "$2" "$3" --release-image-descriptor "$4"
    ;;
  release-package-verify)
    if [[ $# -ne 2 ]]; then
      echo "Usage: $0 release-package-verify <package-directory>" >&2
      exit 2
    fi
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_manifest_producer.py" verify-package "$2"
    ;;
  release-producer-scenario)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_manifest_producer_acceptance.py"
    ;;
  supply-chain)
    "$REPO_ROOT/scripts/verify_supply_chain.sh"
    ;;
  postgres-matrix)
    "$REPO_ROOT/scripts/verify_postgres_matrix.sh"
    ;;
  compose-operational)
    "$REPO_ROOT/scripts/verify_compose_operational.sh"
    ;;
  release-entrypoints)
    "$PYTHON_BIN" "$REPO_ROOT/scripts/release_entrypoints_acceptance.py"
    ;;
  all)
    "$REPO_ROOT/scripts/verify.sh" static
    "$REPO_ROOT/scripts/verify.sh" backend
    "$REPO_ROOT/scripts/verify.sh" e2e
    ;;
  *)
    echo "Usage: $0 {static|unit|backend|integration|postgres|postgres-matrix|fixtures|e2e|performance|performance-external|performance-contract|performance-benchmark|performance-acceptance|reliability|operational|compose-operational|backup|model|supply-chain|release|release-init|release-init-scenario|release-update|release-package|release-package-verify|release-producer-scenario|release-scenario|release-entrypoints|all}" >&2
    exit 2
    ;;
esac
