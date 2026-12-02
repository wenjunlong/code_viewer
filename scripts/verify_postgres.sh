#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATABASE_URL="${A_SYSTEM_TEST_DATABASE_URL:-}"
if [[ -z "$DATABASE_URL" ]]; then
  echo "A_SYSTEM_TEST_DATABASE_URL is required for PostgreSQL acceptance." >&2
  exit 2
fi

SCENARIO_ROOT="$(mktemp -d /tmp/a-system-postgres-acceptance.XXXXXX)"
trap 'rm -rf -- "$SCENARIO_ROOT"' EXIT

export A_SYSTEM_ENVIRONMENT=testing
export A_SYSTEM_DATABASE_URL="$DATABASE_URL"
export A_SYSTEM_AUTO_CREATE_SCHEMA=false
export A_SYSTEM_AUTH_MODE=dev
export A_SYSTEM_ARTIFACT_ROOT="$SCENARIO_ROOT/artifacts"
export A_SYSTEM_ALLOWED_REPOSITORY_ROOTS="[\"$SCENARIO_ROOT\"]"
export A_SYSTEM_ALLOWED_DATABASE_NETWORKS="${A_SYSTEM_TEST_ALLOWED_DATABASE_NETWORKS:-[\"127.0.0.0/8\",\"::1/128\"]}"
export PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

cd "$REPO_ROOT"

assert_migration_shape() {
  A_SYSTEM_EXPECTED_MIGRATION_REVISION="$1" "$PYTHON_BIN" - <<'PY'
import os

from sqlalchemy import inspect

from a_system.database import engine

revision = os.environ["A_SYSTEM_EXPECTED_MIGRATION_REVISION"]
inspector = inspect(engine)
repository_columns = {
    item["name"] for item in inspector.get_columns("repository", schema="meta")
}

has_binding = "database_connection_id" in repository_columns
if has_binding != (revision in {"0002", "0003", "0004", "0005", "0006", "0007"}):
    raise AssertionError(f"revision {revision} has the wrong repository binding shape")
reliability_tables = {
    "db_capture": inspector.has_table("db_capture", schema="core"),
    "worker_heartbeat": inspector.has_table("worker_heartbeat", schema="meta"),
}
expected = revision in {"0003", "0004", "0005", "0006", "0007"}
if any(present != expected for present in reliability_tables.values()):
    raise AssertionError(
        f"revision {revision} has the wrong reliability tables: {reliability_tables}"
    )
has_job_keys = inspector.has_table("job_idempotency_key", schema="meta")
if has_job_keys != (revision in {"0004", "0005", "0006", "0007"}):
    raise AssertionError(f"revision {revision} has the wrong job idempotency table shape")
feedback_tables = {
    "insight_issue": inspector.has_table("insight_issue", schema="meta"),
    "insight_issue_event": inspector.has_table("insight_issue_event", schema="meta"),
}
if any(present != (revision in {"0005", "0006", "0007"}) for present in feedback_tables.values()):
    raise AssertionError(f"revision {revision} has the wrong feedback tables: {feedback_tables}")
evidence_indexes = {
    item["name"] for item in inspector.get_indexes("evidence", schema="core")
}
if ("evidence_lookup_idx" in evidence_indexes) != (revision in {"0006", "0007"}):
    raise AssertionError(f"revision {revision} has the wrong evidence indexes: {evidence_indexes}")
investigation_tables = {
    "investigation": inspector.has_table("investigation", schema="meta"),
    "investigation_step": inspector.has_table("investigation_step", schema="meta"),
    "investigation_claim": inspector.has_table("investigation_claim", schema="meta"),
    "investigation_claim_evidence": inspector.has_table(
        "investigation_claim_evidence", schema="meta"
    ),
}
if any(present != (revision == "0007") for present in investigation_tables.values()):
    raise AssertionError(
        f"revision {revision} has the wrong investigation tables: {investigation_tables}"
    )
engine.dispose()
PY
}

seed_and_assert_feedback() {
  "$PYTHON_BIN" - <<'PY'
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from a_system.database import engine

with engine.begin() as connection:
    project_id = connection.execute(text(
        "SELECT id FROM meta.project WHERE slug = 'migration-alias-probe'"
    )).scalar_one()
    issue_id = connection.execute(text("""
        INSERT INTO meta.insight_issue
          (project_id, target_kind, source_target_id, target_stable_key,
           source_publication_sequence, source_claim_hash, source_snapshot,
           status, revision, created_by)
        VALUES
          (:project_id, 'flow', 42, 'repo:migration:flow:42', 1, repeat('a', 64),
           CAST('{"claim":{"kind":"issue","text":"migration feedback"}}' AS jsonb),
           'open', 1, 'migration-gate')
        RETURNING id
    """), {"project_id": project_id}).scalar_one()
    connection.execute(text("""
        INSERT INTO meta.insight_issue_event (issue_id, event_kind, note, actor)
        VALUES (:issue_id, 'reported', 'migration feedback', 'migration-gate')
    """), {"issue_id": issue_id})

with engine.connect() as connection:
    row = connection.execute(text("""
        SELECT issue.status, issue.revision, event.event_kind, event.note
        FROM meta.insight_issue AS issue
        JOIN meta.insight_issue_event AS event ON event.issue_id = issue.id
        WHERE issue.source_claim_hash = repeat('a', 64)
    """)).one()
    if tuple(row) != ('open', 1, 'reported', 'migration feedback'):
        raise AssertionError(f"feedback migration data differs: {row!r}")

try:
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO meta.insight_issue
              (project_id, target_kind, source_target_id, target_stable_key,
               source_publication_sequence, source_claim_hash, source_snapshot,
               status, revision, created_by)
            SELECT project_id, target_kind, source_target_id, target_stable_key,
                   source_publication_sequence, source_claim_hash, source_snapshot,
                   status, revision, created_by
            FROM meta.insight_issue WHERE source_claim_hash = repeat('a', 64)
        """))
except IntegrityError:
    pass
else:
    raise AssertionError("feedback migration accepted a duplicate tracked claim")
PY
}

seed_idempotency_aliases() {
  "$PYTHON_BIN" - <<'PY'
from sqlalchemy import text
from a_system.database import engine

with engine.begin() as connection:
    project_id = connection.execute(text("""
        INSERT INTO meta.project (slug, name, default_view, retention_count, config_revision)
        VALUES ('migration-alias-probe', 'Migration Alias Probe', 'data', 20, 1)
        RETURNING id
    """)).scalar_one()
    job_id = connection.execute(text("""
        INSERT INTO meta.analysis_job
          (project_id, job_kind, status, priority, idempotency_key, progress,
           attempt, cancel_requested, created_by)
        VALUES
          (:project_id, 'analyze', 'succeeded', 100, 'original-key',
           CAST('{"stage":"complete"}' AS jsonb), 1, false, 'migration-gate')
        RETURNING id
    """), {"project_id": project_id}).scalar_one()
    connection.execute(text("""
        INSERT INTO meta.job_idempotency_key (project_id, idempotency_key, job_id)
        VALUES
          (:project_id, 'original-key', :job_id),
          (:project_id, 'merged-key', :job_id)
    """), {"project_id": project_id, "job_id": job_id})
PY
}

assert_downgraded_alias_payload() {
  "$PYTHON_BIN" - <<'PY'
from sqlalchemy import text
from a_system.database import engine

with engine.connect() as connection:
    aliases = connection.execute(text("""
        SELECT progress -> '_job_idempotency_aliases'
        FROM meta.analysis_job
        WHERE idempotency_key = 'original-key'
    """)).scalar_one()
    if sorted(aliases) != ['merged-key', 'original-key']:
        raise AssertionError(f"downgrade lost idempotency aliases: {aliases!r}")
PY
}

assert_restored_aliases_and_scope() {
  "$PYTHON_BIN" - <<'PY'
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from a_system.database import engine

with engine.connect() as connection:
    aliases = set(connection.execute(text("""
        SELECT key.idempotency_key
        FROM meta.job_idempotency_key AS key
        JOIN meta.analysis_job AS job ON job.id = key.job_id
        WHERE job.idempotency_key = 'original-key'
    """)).scalars())
    marker = connection.execute(text("""
        SELECT progress ? '_job_idempotency_aliases'
        FROM meta.analysis_job WHERE idempotency_key = 'original-key'
    """)).scalar_one()
    if aliases != {'original-key', 'merged-key'} or marker:
        raise AssertionError(f"upgrade did not restore aliases cleanly: {aliases!r}, marker={marker}")

try:
    with engine.begin() as connection:
        other_project = connection.execute(text("""
            INSERT INTO meta.project (slug, name, default_view, retention_count, config_revision)
            VALUES ('migration-other-project', 'Migration Other Project', 'data', 20, 1)
            RETURNING id
        """)).scalar_one()
        job_id = connection.execute(text("""
            SELECT id FROM meta.analysis_job WHERE idempotency_key = 'original-key'
        """)).scalar_one()
        connection.execute(text("""
            INSERT INTO meta.job_idempotency_key (project_id, idempotency_key, job_id)
            VALUES (:project_id, 'cross-project-key', :job_id)
        """), {"project_id": other_project, "job_id": job_id})
except IntegrityError:
    pass
else:
    raise AssertionError("job idempotency alias accepted a cross-project job")
PY
}

"$PYTHON_BIN" -m alembic upgrade 0001
assert_migration_shape 0001
"$PYTHON_BIN" -m alembic upgrade 0002
assert_migration_shape 0002
"$PYTHON_BIN" -m alembic upgrade 0003
assert_migration_shape 0003
"$PYTHON_BIN" -m alembic upgrade 0004
assert_migration_shape 0004
seed_idempotency_aliases
"$PYTHON_BIN" -m alembic upgrade 0005
assert_migration_shape 0005
seed_and_assert_feedback
"$PYTHON_BIN" -m alembic upgrade 0006
assert_migration_shape 0006
"$PYTHON_BIN" -m alembic upgrade 0007
assert_migration_shape 0007
"$PYTHON_BIN" -m alembic downgrade 0005
assert_migration_shape 0005
"$PYTHON_BIN" -m alembic upgrade 0007
assert_migration_shape 0007
"$PYTHON_BIN" -m alembic downgrade 0003
assert_migration_shape 0003
assert_downgraded_alias_payload
"$PYTHON_BIN" -m alembic upgrade head
assert_migration_shape 0007
assert_restored_aliases_and_scope
"$PYTHON_BIN" -m alembic downgrade base
"$PYTHON_BIN" -m alembic upgrade head
assert_migration_shape 0007
"$PYTHON_BIN" -m pytest -q backend/postgres_tests/test_postgresql_scenario.py
