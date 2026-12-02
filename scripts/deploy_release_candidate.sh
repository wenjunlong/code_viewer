#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PACKAGE="${1:-}"
DOCKER_BIN="${DOCKER_BIN:-docker}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [[ -z "$PACKAGE" || ! -d "$PACKAGE" ]]; then
  echo "Usage: $0 <production-release-evidence-directory>" >&2
  exit 2
fi
PACKAGE="$(cd "$PACKAGE" && pwd)"
MANIFEST="$PACKAGE/release-status.json"
DESCRIPTOR="$PACKAGE/candidate-image/release-image.json"

PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}" \
  "$PYTHON_BIN" "$REPO_ROOT/scripts/release_manifest_producer.py" \
  verify-package "$PACKAGE" >/dev/null
read -r source_revision build_digest < <(
  "$PYTHON_BIN" - "$MANIFEST" <<'PY'
import json
import sys

candidate = json.load(open(sys.argv[1], encoding="utf-8"))["candidate"]
print(candidate["source_revision"], candidate["build_digest"])
PY
)
"$PYTHON_BIN" "$REPO_ROOT/scripts/release_image_artifact.py" verify \
  --descriptor "$DESCRIPTOR" --source-revision "$source_revision" \
  --build-digest "$build_digest" --load >/dev/null

release_tag="a-system:release-${build_digest:0:16}"
"$DOCKER_BIN" image tag "sha256:$build_digest" "$release_tag"
export A_SYSTEM_APP_IMAGE="$release_tag"
export A_SYSTEM_RELEASE_BUILD_DIGEST="$build_digest"

"$DOCKER_BIN" compose -f "$REPO_ROOT/deploy/compose.yaml" up \
  --no-build --wait --wait-timeout 180
for service in migrate web worker; do
  image_id="$($DOCKER_BIN compose -f "$REPO_ROOT/deploy/compose.yaml" images -q "$service")"
  actual="$($DOCKER_BIN image inspect --format '{{.Id}}' "$image_id")"
  if [[ "$actual" != "sha256:$build_digest" ]]; then
    echo "$service is not running the frozen release candidate" >&2
    exit 1
  fi
done
printf '{"build_digest":"%s","image":"%s","status":"deployed"}\n' \
  "$build_digest" "$release_tag"
