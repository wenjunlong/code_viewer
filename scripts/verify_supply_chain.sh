#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="${A_SYSTEM_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
REPORT_ROOT="${A_SYSTEM_SUPPLY_CHAIN_REPORT_DIR:-$REPO_ROOT/build/supply-chain}"
if [[ -x "$REPO_ROOT/.venv/bin/pip-audit" ]]; then
  DEFAULT_PIP_AUDIT_BIN="$REPO_ROOT/.venv/bin/pip-audit"
else
  DEFAULT_PIP_AUDIT_BIN="pip-audit"
fi
PIP_AUDIT_BIN="${PIP_AUDIT_BIN:-$DEFAULT_PIP_AUDIT_BIN}"
NPM_BIN="${NPM_BIN:-npm}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
TRIVY_BIN="${TRIVY_BIN:-trivy}"
RELEASE_IMAGE="${A_SYSTEM_RELEASE_IMAGE:-}"
EXPECTED_BUILD_DIGEST="${A_SYSTEM_RELEASE_BUILD_DIGEST:-}"
SCANNED_BUILD_DIGEST=""

emit() {
  local status="$1"
  local reason="$2"
  mkdir -p "$REPORT_ROOT"
  python3 - "$status" "$reason" "$SCANNED_BUILD_DIGEST" <<'PY' \
    | tee "$REPORT_ROOT/summary.json"
import json
import sys

status, reason, digest = sys.argv[1:]
print(json.dumps({
    "schema_version": 1,
    "gate": "G07",
    "status": status,
    "reason": reason,
    "build_digest": digest or None,
}, sort_keys=True))
PY
}

not_run() {
  emit "not-run" "$1"
  exit 3
}

failed() {
  emit "failed" "$1"
  exit 1
}

is_external_failure() {
  grep -Eiq 'network is unreachable|temporary failure|timed out|tls handshake timeout|no such host|could not resolve|connection reset|context deadline exceeded|failed to (download|fetch)|unable to download|unexpected eof|ENETUNREACH|EAI_AGAIN|ECONNREFUSED|ETIMEDOUT|registry.*connection refused|cannot connect to the docker daemon|permission denied.*docker' "$1"
}

if [[ ! -f "$REPO_ROOT/.dockerignore" ]]; then
  failed "Docker build context exclusions are missing"
fi
for pattern in '.git' '.venv' 'artifacts' 'build' 'frontend/node_modules' \
  'deploy/secrets/*'; do
  if ! grep -Fqx "$pattern" "$REPO_ROOT/.dockerignore"; then
    failed "Docker build context does not exclude $pattern"
  fi
done

workflow_root="$REPO_ROOT/.github/workflows"
if [[ ! -d "$workflow_root" ]]; then
  failed "GitHub Actions workflows are missing"
fi
while IFS= read -r action_reference; do
  if [[ ! "$action_reference" =~ @([0-9a-f]{40})([[:space:]]*#.*)?$ ]]; then
    failed "GitHub Action is not pinned to an immutable commit: $action_reference"
  fi
done < <(grep -RhE 'uses:[[:space:]]+actions/' "$workflow_root" || true)

for tool in "$PIP_AUDIT_BIN" "$NPM_BIN" "$DOCKER_BIN" "$TRIVY_BIN"; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    not_run "required external tool is unavailable"
  fi
done
if [[ ! -f "$REPO_ROOT/backend/requirements.lock" ]]; then
  failed "backend requirements lock is missing"
fi
if [[ ! -f "$REPO_ROOT/frontend/package-lock.json" ]]; then
  not_run "frontend lock file is unavailable"
fi
if [[ -z "$RELEASE_IMAGE" ]]; then
  not_run "A_SYSTEM_RELEASE_IMAGE is not configured"
fi
mkdir -p "$REPORT_ROOT"
if ! "$DOCKER_BIN" info >"$REPORT_ROOT/docker-info.log" 2>&1; then
  not_run "Docker daemon is unavailable"
fi
image_identifier="$($DOCKER_BIN image inspect --format '{{.Id}}' "$RELEASE_IMAGE" 2>"$REPORT_ROOT/image-inspect.stderr")" \
  || failed "release image cannot be inspected"
if [[ ! "$image_identifier" =~ ^sha256:([0-9a-f]{64})$ ]]; then
  failed "release image has no immutable SHA-256 identifier"
fi
SCANNED_BUILD_DIGEST="${BASH_REMATCH[1]}"
if [[ "$EXPECTED_BUILD_DIGEST" == sha256:* ]]; then
  EXPECTED_BUILD_DIGEST="${EXPECTED_BUILD_DIGEST#sha256:}"
fi
if [[ -z "$EXPECTED_BUILD_DIGEST" ]]; then
  failed "A_SYSTEM_RELEASE_BUILD_DIGEST is not configured"
fi
if [[ ! "$EXPECTED_BUILD_DIGEST" =~ ^[0-9a-f]{64}$ ]]; then
  failed "A_SYSTEM_RELEASE_BUILD_DIGEST is not a SHA-256 digest"
fi
if [[ "$SCANNED_BUILD_DIGEST" != "$EXPECTED_BUILD_DIGEST" ]]; then
  failed "scanned image does not match the release candidate build digest"
fi

if ! "$PIP_AUDIT_BIN" --requirement "$REPO_ROOT/backend/requirements.lock" \
  --format json --output "$REPORT_ROOT/python-audit.json" \
  >"$REPORT_ROOT/python-audit.stdout" 2>"$REPORT_ROOT/python-audit.stderr"; then
  if is_external_failure "$REPORT_ROOT/python-audit.stderr"; then
    not_run "Python vulnerability service is unreachable"
  fi
  failed "Python dependency audit found vulnerabilities or invalid input"
fi

if ! (cd "$REPO_ROOT/frontend" && "$NPM_BIN" audit --package-lock-only --audit-level=high --json) \
  >"$REPORT_ROOT/npm-audit.json" 2>"$REPORT_ROOT/npm-audit.stderr"; then
  if is_external_failure "$REPORT_ROOT/npm-audit.stderr" || \
    is_external_failure "$REPORT_ROOT/npm-audit.json"; then
    not_run "npm vulnerability service is unreachable"
  fi
  failed "npm dependency audit found high-severity vulnerabilities"
fi

os_audit_result=0
language_audit_result=0
"$TRIVY_BIN" image --pkg-types os --vuln-severity-source debian \
  --format json --output "$REPORT_ROOT/image-os-audit.json" \
  --severity HIGH,CRITICAL --exit-code 1 "$RELEASE_IMAGE" \
  >"$REPORT_ROOT/image-os-audit.stdout" 2>"$REPORT_ROOT/image-os-audit.stderr" \
  || os_audit_result=$?
"$TRIVY_BIN" image --pkg-types library \
  --format json --output "$REPORT_ROOT/image-language-audit.json" \
  --severity HIGH,CRITICAL --exit-code 1 "$RELEASE_IMAGE" \
  >"$REPORT_ROOT/image-language-audit.stdout" 2>"$REPORT_ROOT/image-language-audit.stderr" \
  || language_audit_result=$?
python3 - "$REPORT_ROOT/image-os-audit.json" "$REPORT_ROOT/image-language-audit.json" \
  "$REPORT_ROOT/image-audit.json" <<'PY'
import json
import sys
from pathlib import Path

os_report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
language_report = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
combined = dict(os_report)
combined["Results"] = os_report.get("Results", []) + language_report.get("Results", [])
Path(sys.argv[3]).write_text(json.dumps(combined, sort_keys=True) + "\n", encoding="utf-8")
PY
cat "$REPORT_ROOT/image-os-audit.stdout" "$REPORT_ROOT/image-language-audit.stdout" \
  >"$REPORT_ROOT/image-audit.stdout"
cat "$REPORT_ROOT/image-os-audit.stderr" "$REPORT_ROOT/image-language-audit.stderr" \
  >"$REPORT_ROOT/image-audit.stderr"
if [[ "$os_audit_result" -ne 0 || "$language_audit_result" -ne 0 ]]; then
  if is_external_failure "$REPORT_ROOT/image-audit.stderr"; then
    not_run "container vulnerability database or registry is unreachable"
  fi
  failed "container image audit found high or critical vulnerabilities"
fi
if ! "$TRIVY_BIN" image --format cyclonedx --output "$REPORT_ROOT/image-sbom.cdx.json" \
  "$RELEASE_IMAGE" >"$REPORT_ROOT/image-sbom.stdout" 2>"$REPORT_ROOT/image-sbom.stderr"; then
  if is_external_failure "$REPORT_ROOT/image-sbom.stderr"; then
    not_run "container SBOM database or registry is unreachable"
  fi
  failed "container SBOM generation failed"
fi

emit "passed" "Python, npm, and container image audits passed"
