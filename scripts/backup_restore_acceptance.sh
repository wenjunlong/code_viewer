#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
ADMIN_URL="${A_SYSTEM_BACKUP_TEST_ADMIN_URL:-}"
SERVER_URL="${A_SYSTEM_BACKUP_TEST_SERVER_URL:-}"
if [[ -z "$ADMIN_URL" || -z "$SERVER_URL" ]]; then
  echo "A_SYSTEM_BACKUP_TEST_ADMIN_URL and A_SYSTEM_BACKUP_TEST_SERVER_URL are required." >&2
  exit 2
fi

SOURCE_DATABASE="a_system_backup_source"
TARGET_DATABASE="a_system_backup_restore"
SOURCE_URL="$SERVER_URL/$SOURCE_DATABASE"
TARGET_URL="$SERVER_URL/$TARGET_DATABASE"
SCENARIO_ROOT="$(mktemp -d /tmp/a-system-backup-acceptance.XXXXXX)"
REPORT_DIR="${A_SYSTEM_BACKUP_ACCEPTANCE_REPORT_DIR:-}"

cleanup() {
  psql --no-psqlrc --dbname="$ADMIN_URL" --set=ON_ERROR_STOP=1 <<SQL >/dev/null 2>&1 || true
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE datname IN ('$SOURCE_DATABASE', '$TARGET_DATABASE') AND pid <> pg_backend_pid();
DROP DATABASE IF EXISTS $SOURCE_DATABASE;
DROP DATABASE IF EXISTS $TARGET_DATABASE;
SQL
  rm -rf -- "$SCENARIO_ROOT"
}
trap cleanup EXIT

CLIENT_MAJOR="$(pg_dump --version | sed -E 's/^[^0-9]*([0-9]+)(\.[0-9]+)?.*/\1/')"
SERVER_MAJOR="$(psql --no-psqlrc --dbname="$ADMIN_URL" --tuples-only --no-align -c 'SHOW server_version_num' | awk '{print int($1 / 10000)}')"
if [[ "$CLIENT_MAJOR" != "$SERVER_MAJOR" ]]; then
  echo "pg_dump major $CLIENT_MAJOR does not match PostgreSQL server major $SERVER_MAJOR" >&2
  exit 1
fi

psql --no-psqlrc --dbname="$ADMIN_URL" --set=ON_ERROR_STOP=1 <<SQL >/dev/null
DROP DATABASE IF EXISTS $SOURCE_DATABASE;
DROP DATABASE IF EXISTS $TARGET_DATABASE;
CREATE DATABASE $SOURCE_DATABASE;
CREATE DATABASE $TARGET_DATABASE;
SQL

mkdir -p "$SCENARIO_ROOT/source-artifacts/sha256/ab"
printf '%s\n' 'artifact-one-content' > "$SCENARIO_ROOT/source-artifacts/sha256/ab/one.txt"
printf '%s\n' '中文证据片段' > "$SCENARIO_ROOT/source-artifacts/evidence.txt"
ARTIFACT_SHA="$(sha256sum "$SCENARIO_ROOT/source-artifacts/sha256/ab/one.txt" | awk '{print $1}')"
printf '%s\n' "${SOURCE_URL/postgresql:/postgresql+psycopg:}" > "$SCENARIO_ROOT/source-url"
printf '%s\n' "${TARGET_URL/postgresql:/postgresql+psycopg:}" > "$SCENARIO_ROOT/target-url"
chmod 600 "$SCENARIO_ROOT/source-url" "$SCENARIO_ROOT/target-url"

(
  cd "$REPO_ROOT"
  A_SYSTEM_DATABASE_URL="${SOURCE_URL/postgresql:/postgresql+psycopg:}" \
    "$PYTHON_BIN" -m alembic -c alembic.ini upgrade head >/dev/null
)

psql --no-psqlrc --dbname="$SOURCE_URL" --set=ON_ERROR_STOP=1 <<SQL >/dev/null
INSERT INTO meta.project
  (id, slug, name, default_view, retention_count, config_revision)
VALUES (1, 'refund-system', 'Refund System', 'data', 20, 1);
INSERT INTO meta.analysis_input
  (id, project_id, branch_key, fingerprint, state, config_snapshot, ready_at)
VALUES
  (1, 1, 'main', repeat('1', 64), 'ready', '{"version":"v1"}', now()),
  (2, 1, 'main', repeat('2', 64), 'ready', '{"version":"v2"}', now());
INSERT INTO meta.analysis_job
  (id, project_id, input_id, job_kind, status, priority, idempotency_key,
   target_fingerprint, progress, attempt, cancel_requested, created_by, finished_at)
VALUES
  (1, 1, 1, 'analyze', 'succeeded', 100, 'backup-v1', repeat('1', 64),
   '{"stage":"published"}', 1, false, 'backup-acceptance', now()),
  (2, 1, 2, 'analyze', 'succeeded', 100, 'backup-v2', repeat('2', 64),
   '{"stage":"published"}', 1, false, 'backup-acceptance', now());
INSERT INTO core.artifact
  (id, project_id, artifact_kind, sha256, size_bytes, storage_key, media_type)
VALUES
  (1, 1, 'source', '$ARTIFACT_SHA', 21, 'sha256/ab/one.txt', 'text/plain');
INSERT INTO core.evidence
  (id, input_id, evidence_kind, artifact_id, locator, excerpt_sha256)
VALUES
  (1, 1, 'source', 1, '{"path":"RefundService.java","line":10}', repeat('a', 64)),
  (2, 2, 'source', 1, '{"path":"RefundService.java","line":20}', repeat('b', 64));
INSERT INTO meta.publication
  (id, project_id, sequence, input_id, job_id, base_publication_id, status, summary, pinned)
VALUES
  (1, 1, 1, 1, 1, NULL, 'published', '{"version":"v1"}', true),
  (2, 1, 2, 2, 2, 1, 'published', '{"version":"v2"}', false);
INSERT INTO meta.project_state (project_id, current_publication_id, target_input_id)
VALUES (1, 2, 2);
INSERT INTO read_ui.document
  (publication_id, project_id, document_kind, document_key, payload, checksum)
VALUES
  (1, 1, 'overview', 'overview', '{"summary":"refund v1","sequence":1}', repeat('c', 64)),
  (2, 1, 'overview', 'overview', '{"summary":"refund v2","sequence":2}', repeat('d', 64));
INSERT INTO meta.insight_issue
  (id, project_id, target_kind, source_target_id, target_stable_key,
   source_publication_sequence, source_claim_hash, source_snapshot, status,
   revision, created_by)
VALUES
  (1, 1, 'flow', 42, 'repo:refund:flow:42', 2, repeat('e', 64),
   '{"claim":{"kind":"issue","text":"Refund retry may duplicate a payment"},"claim_index":0,"target_id":42,"target_kind":"flow"}',
   'open', 2, 'backup-acceptance');
INSERT INTO meta.insight_issue_event
  (id, issue_id, event_kind, note, actor)
VALUES
  (1, 1, 'reported', 'Investigate before the next release', 'backup-acceptance'),
  (2, 1, 'commented', 'Reproduced against the published flow', 'feedback-user');
SQL

"$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" backup \
  --database-url-file "$SCENARIO_ROOT/source-url" \
  --artifact-root "$SCENARIO_ROOT/source-artifacts" \
  --output "$SCENARIO_ROOT/backup" \
  --maintenance-confirmed >/dev/null
"$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" verify \
  --backup "$SCENARIO_ROOT/backup" >/dev/null

if "$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" backup \
  --database-url-file "$SCENARIO_ROOT/source-url" \
  --artifact-root "$SCENARIO_ROOT/source-artifacts" \
  --output "$SCENARIO_ROOT/backup" \
  --maintenance-confirmed >/dev/null 2>&1; then
  echo "backup unexpectedly overwrote an existing target" >&2
  exit 1
fi

"$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" restore \
  --database-url-file "$SCENARIO_ROOT/target-url" \
  --artifact-target "$SCENARIO_ROOT/restored-artifacts" \
  --backup "$SCENARIO_ROOT/backup" >/dev/null

STATE_QUERY="SELECT json_build_object(
  'project', (SELECT slug FROM meta.project WHERE id = 1),
  'current_sequence', (SELECT p.sequence FROM meta.project_state s JOIN meta.publication p ON p.id = s.current_publication_id WHERE s.project_id = 1),
  'publication_sequences', (SELECT json_agg(sequence ORDER BY sequence) FROM meta.publication WHERE project_id = 1),
  'evidence_count', (SELECT count(*) FROM core.evidence),
  'artifact', (SELECT json_build_object('sha256', sha256, 'storage_key', storage_key) FROM core.artifact WHERE id = 1),
  'documents', (SELECT json_agg(payload ORDER BY publication_id) FROM read_ui.document WHERE project_id = 1),
  'feedback_issues', (SELECT json_agg(json_build_object(
    'id', id,
    'target_kind', target_kind,
    'target_stable_key', target_stable_key,
    'source_publication_sequence', source_publication_sequence,
    'source_claim_hash', source_claim_hash,
    'source_snapshot', source_snapshot,
    'status', status,
    'revision', revision,
    'created_by', created_by
  ) ORDER BY id) FROM meta.insight_issue WHERE project_id = 1),
  'feedback_events', (SELECT json_agg(json_build_object(
    'id', id,
    'issue_id', issue_id,
    'event_kind', event_kind,
    'note', note,
    'actor', actor
  ) ORDER BY id) FROM meta.insight_issue_event WHERE issue_id = 1)
)::text"
SOURCE_ROWS="$(psql --no-psqlrc --dbname="$SOURCE_URL" --tuples-only --no-align -c "$STATE_QUERY")"
TARGET_ROWS="$(psql --no-psqlrc --dbname="$TARGET_URL" --tuples-only --no-align -c "$STATE_QUERY")"
if [[ "$SOURCE_ROWS" != "$TARGET_ROWS" ]]; then
  echo "restored PostgreSQL content differs from the source" >&2
  exit 1
fi
cmp "$SCENARIO_ROOT/source-artifacts/sha256/ab/one.txt" \
  "$SCENARIO_ROOT/restored-artifacts/sha256/ab/one.txt"
cmp "$SCENARIO_ROOT/source-artifacts/evidence.txt" \
  "$SCENARIO_ROOT/restored-artifacts/evidence.txt"

if "$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" restore \
  --database-url-file "$SCENARIO_ROOT/target-url" \
  --artifact-target "$SCENARIO_ROOT/restored-artifacts" \
  --backup "$SCENARIO_ROOT/backup" >/dev/null 2>&1; then
  echo "restore unexpectedly overwrote non-empty targets" >&2
  exit 1
fi

if [[ -n "$REPORT_DIR" ]]; then
  mkdir -p "$REPORT_DIR"
  cp "$SCENARIO_ROOT/backup/manifest.json" "$REPORT_DIR/backup-manifest.json"
  cp "$SCENARIO_ROOT/backup/manifest.sha256" "$REPORT_DIR/backup-manifest.sha256"
  cat >"$REPORT_DIR/restore-result.json" <<'JSON'
{
  "actual_schema": true,
  "artifacts_equal": true,
  "backup_verified": true,
  "current_and_history": true,
  "database_equal": true,
  "evidence_and_artifact_refs": true,
  "feedback_issue_and_events": true,
  "overwrite_refused": true,
  "restore_completed": true
}
JSON
fi

printf '%s\n' '{"backup_restore":true,"actual_schema":true,"current_and_history":true,"evidence_and_artifact_refs":true,"feedback_issue_and_events":true,"database_equal":true,"artifacts_equal":true,"overwrite_refused":true}'
