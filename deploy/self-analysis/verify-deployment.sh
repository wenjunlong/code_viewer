#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_FILE="$ROOT/deploy/compose.self-analysis.yaml"
DATABASE_CREDENTIAL_FILE="$ROOT/deploy/self-analysis/database-credentials.env"

fail() {
  echo "verification failed: $*" >&2
  exit 1
}

for service in postgres web worker gateway; do
  running="$(docker compose -f "$COMPOSE_FILE" ps --services --filter status=running)"
  grep -Fxq "$service" <<<"$running" || fail "$service is not running"
done

[[ "$(stat -c '%a' "$DATABASE_CREDENTIAL_FILE")" == "600" ]] || \
  fail "database credentials must be mode 0600"

psql_command=(
  docker compose -f "$COMPOSE_FILE" exec -T postgres
  psql -U a_system -d a_system -At -v ON_ERROR_STOP=1
)

revision="$("${psql_command[@]}" -c "SELECT version_num FROM alembic_version")"
[[ "$revision" == "0007" ]] || fail "expected migration 0007, got $revision"

role_flags="$("${psql_command[@]}" -F '|' -c \
  "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication
   FROM pg_roles WHERE rolname = 'a_system_catalog_reader'")"
[[ "$role_flags" == "f|f|f|f" ]] || fail "catalog reader has elevated role attributes"

privileges="$("${psql_command[@]}" -F '|' -c \
  "SELECT has_table_privilege('a_system_catalog_reader', 'meta.project', 'SELECT'),
          has_schema_privilege('a_system_catalog_reader', 'meta', 'USAGE'),
          has_schema_privilege('a_system_catalog_reader', 'core', 'USAGE')")"
[[ "$privileges" == "f|t|t" ]] || fail "catalog reader privileges are not metadata-only"

curl -fsS http://127.0.0.1:18000/health/ready >/dev/null || fail "host-local Web health failed"
gateway_status="$(curl -sS -o /dev/null -w '%{http_code}' \
  http://127.0.0.1:8000/health/ready)"
[[ "$gateway_status" == "200" ]] || fail "gateway health endpoint is not directly accessible"

curl -fsS http://127.0.0.1:18000/api/v1/workers >/dev/null || fail "Worker API failed"
overview="$(curl -fsS http://127.0.0.1:18000/api/v1/projects/1/overview)"
flows="$(curl -fsS 'http://127.0.0.1:18000/api/v1/projects/1/flows?limit=200')"
data_objects="$(curl -fsS 'http://127.0.0.1:18000/api/v1/projects/1/data-objects?limit=200')"
sequence="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["publication_sequence"])' <<<"$overview")"
graph_index="$(curl -fsS \
  -H "X-Publication-Sequence: $sequence" \
  'http://127.0.0.1:18000/api/v1/projects/1/graphs?limit=200')"

graph_tmp="$(mktemp -d)"
trap 'rm -rf "$graph_tmp"' EXIT
printf '%s' "$graph_index" >"$graph_tmp/index.json"
python3 - "$graph_tmp/index.json" >"$graph_tmp/requests.tsv" <<'PY'
import json
import sys
from pathlib import Path

envelope = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
items = envelope.get("data", {}).get("items", [])
if not isinstance(items, list):
    raise SystemExit("verification failed: graph index has no item list")

required = ("system_context", "control_flow", "data_lineage", "database_er")
by_kind = {}
for item in items:
    if isinstance(item, dict) and item.get("graph_kind") in required:
        by_kind.setdefault(item["graph_kind"], item)
missing = [kind for kind in required if kind not in by_kind]
if missing:
    raise SystemExit(
        "verification failed: graph index is missing required graph kinds: "
        + ", ".join(missing)
    )
for kind in required:
    item = by_kind[kind]
    subject_id = item.get("subject_id")
    if not isinstance(subject_id, int) or subject_id <= 0:
        raise SystemExit(f"verification failed: {kind} graph has invalid subject_id")
    print(f"{kind}\t{subject_id}")
PY

while IFS=$'\t' read -r graph_kind subject_id; do
  curl -fsS \
    -H "X-Publication-Sequence: $sequence" \
    "http://127.0.0.1:18000/api/v1/projects/1/graphs/$graph_kind/$subject_id" \
    >"$graph_tmp/$graph_kind.json"
done <"$graph_tmp/requests.tsv"

python3 - "$overview" "$flows" "$data_objects" "$graph_tmp" <<'PY'
import json
import sys
from pathlib import Path

overview, flows, data_objects = (json.loads(value) for value in sys.argv[1:4])
graph_root = Path(sys.argv[4])
sequence = overview["publication_sequence"]
flow_items = flows["data"]["items"]
data_items = data_objects["data"]["items"]
if flows["publication_sequence"] != sequence or data_objects["publication_sequence"] != sequence:
    raise SystemExit("verification failed: publication sequences do not match")
if not flow_items or not data_items:
    raise SystemExit("verification failed: published knowledge is empty")

graph_index = json.loads((graph_root / "index.json").read_text(encoding="utf-8"))
if graph_index.get("publication_sequence") != sequence:
    raise SystemExit("verification failed: graph index publication sequence does not match")

required_kinds = ("system_context", "control_flow", "data_lineage", "database_er")
for graph_kind in required_kinds:
    envelope = json.loads((graph_root / f"{graph_kind}.json").read_text(encoding="utf-8"))
    if envelope.get("publication_sequence") != sequence:
        raise SystemExit(
            f"verification failed: {graph_kind} publication sequence does not match"
        )
    graph = envelope.get("data")
    if not isinstance(graph, dict) or graph.get("graph_kind") != graph_kind:
        raise SystemExit(f"verification failed: {graph_kind} graph payload is invalid")
    nodes = graph.get("nodes")
    edges = graph.get("edges")
    limitations = graph.get("limitations")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise SystemExit(f"verification failed: {graph_kind} graph has invalid collections")
    if not nodes and not (isinstance(limitations, list) and limitations):
        raise SystemExit(
            f"verification failed: empty {graph_kind} graph has no explicit limitation"
        )
    node_ids = [node.get("id") for node in nodes if isinstance(node, dict)]
    edge_ids = [edge.get("id") for edge in edges if isinstance(edge, dict)]
    if len(node_ids) != len(nodes) or len(node_ids) != len(set(node_ids)):
        raise SystemExit(f"verification failed: {graph_kind} node IDs are invalid")
    if len(edge_ids) != len(edges) or len(edge_ids) != len(set(edge_ids)):
        raise SystemExit(f"verification failed: {graph_kind} edge IDs are invalid")
    node_id_set = set(node_ids)
    dangling = [
        edge.get("id")
        for edge in edges
        if edge.get("source") not in node_id_set or edge.get("target") not in node_id_set
    ]
    if dangling:
        raise SystemExit(
            f"verification failed: {graph_kind} has dangling edges: {dangling}"
        )
    coverage = graph.get("coverage")
    if not isinstance(coverage, dict):
        raise SystemExit(f"verification failed: {graph_kind} graph has no coverage")
    if coverage.get("included_node_count") != len(nodes):
        raise SystemExit(f"verification failed: {graph_kind} node coverage does not match")
    if coverage.get("included_edge_count") != len(edges):
        raise SystemExit(f"verification failed: {graph_kind} edge coverage does not match")
print(
    f"deployment verified: publication={sequence} "
    f"flows={len(flow_items)} data_objects={len(data_items)} "
    f"graph_kinds={len(required_kinds)}"
)
PY
