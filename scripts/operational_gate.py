from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _run(
    command: list[str], environment: dict[str, str], *, expect_success: bool = True
) -> str:
    result = subprocess.run(
        command,
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if expect_success and result.returncode != 0:
        raise RuntimeError(
            result.stderr.strip() or result.stdout.strip() or "command failed"
        )
    return result.stdout + result.stderr


def _revision(database: Path) -> str:
    with sqlite3.connect(database) as connection:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    if row is None:
        raise AssertionError("migration revision is missing")
    return str(row[0])


def _schema_state(database: Path) -> tuple[set[str], set[str], set[str]]:
    with sqlite3.connect(database) as connection:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        repository_columns = (
            {str(row[1]) for row in connection.execute("PRAGMA table_info(repository)")}
            if "repository" in tables
            else set()
        )
        evidence_indexes = (
            {str(row[1]) for row in connection.execute("PRAGMA index_list(evidence)")}
            if "evidence" in tables
            else set()
        )
    return tables, repository_columns, evidence_indexes


def _assert_revision_schema(database: Path, revision: str) -> None:
    tables, repository_columns, evidence_indexes = _schema_state(database)
    if revision == "base":
        if "project" in tables:
            raise AssertionError("downgrade base retained the V1 application schema")
        return
    if "project" not in tables or "repository" not in tables:
        raise AssertionError(f"revision {revision} omitted the frozen base schema")
    has_binding = "database_connection_id" in repository_columns
    if has_binding != (revision in {"0002", "0003", "0004", "0005", "0006", "0007"}):
        raise AssertionError(
            f"revision {revision} has the wrong repository binding shape"
        )
    reliability_tables = {"db_capture", "worker_heartbeat"}
    present = reliability_tables & tables
    expected = (
        reliability_tables
        if revision in {"0003", "0004", "0005", "0006", "0007"}
        else set()
    )
    if present != expected:
        raise AssertionError(
            f"revision {revision} has the wrong reliability tables: {sorted(present)}"
        )
    has_job_keys = "job_idempotency_key" in tables
    if has_job_keys != (revision in {"0004", "0005", "0006", "0007"}):
        raise AssertionError(
            f"revision {revision} has the wrong job idempotency table shape"
        )
    feedback_tables = {"insight_issue", "insight_issue_event"}
    feedback_present = feedback_tables & tables
    feedback_expected = (
        feedback_tables if revision in {"0005", "0006", "0007"} else set()
    )
    if feedback_present != feedback_expected:
        raise AssertionError(
            f"revision {revision} has the wrong feedback tables: {sorted(feedback_present)}"
        )
    if ("evidence_lookup_idx" in evidence_indexes) != (revision in {"0006", "0007"}):
        raise AssertionError(
            f"revision {revision} has the wrong evidence indexes: {sorted(evidence_indexes)}"
        )
    investigation_tables = {
        "investigation",
        "investigation_step",
        "investigation_claim",
        "investigation_claim_evidence",
    }
    investigation_present = investigation_tables & tables
    investigation_expected = investigation_tables if revision == "0007" else set()
    if investigation_present != investigation_expected:
        raise AssertionError(
            f"revision {revision} has the wrong investigation tables: "
            f"{sorted(investigation_present)}"
        )


def _seed_idempotency_aliases(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO project (id, slug, name, default_view, retention_count, config_revision) "
            "VALUES (1, 'migration-probe', 'Migration Probe', 'data', 20, 1)"
        )
        connection.execute(
            "INSERT INTO analysis_job "
            "(id, project_id, job_kind, status, priority, idempotency_key, progress, attempt, "
            "cancel_requested, created_by) VALUES "
            "(1, 1, 'analyze', 'succeeded', 100, 'original-key', '{\"stage\":\"complete\"}', 1, 0, 'gate')"
        )
        connection.execute(
            "INSERT INTO job_idempotency_key (project_id, idempotency_key, job_id) "
            "VALUES (1, 'original-key', 1), (1, 'merged-key', 1)"
        )


def _assert_preserved_idempotency_aliases(database: Path, revision: str) -> None:
    with sqlite3.connect(database) as connection:
        progress = json.loads(
            str(
                connection.execute(
                    "SELECT progress FROM analysis_job WHERE id = 1"
                ).fetchone()[0]
            )
        )
        if revision == "0003":
            if sorted(progress.get("_job_idempotency_aliases", [])) != [
                "merged-key",
                "original-key",
            ]:
                raise AssertionError(
                    "downgrade did not preserve every accepted idempotency key"
                )
            return
        aliases = {
            str(row[0])
            for row in connection.execute(
                "SELECT idempotency_key FROM job_idempotency_key WHERE project_id = 1"
            )
        }
        if aliases != {"original-key", "merged-key"}:
            raise AssertionError(
                "upgrade did not restore every accepted idempotency key"
            )
        if "_job_idempotency_aliases" in progress:
            raise AssertionError(
                "upgrade retained the migration-only idempotency payload"
            )


def _seed_and_assert_feedback(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        issue_id = connection.execute(
            "INSERT INTO insight_issue "
            "(project_id, target_kind, source_target_id, target_stable_key, "
            "source_publication_sequence, source_claim_hash, source_snapshot, status, revision, created_by) "
            "VALUES (1, 'flow', 42, 'repo:migration:flow:42', 1, ?, ?, 'open', 1, 'gate') "
            "RETURNING id",
            ("a" * 64, '{"claim":{"kind":"issue","text":"migration feedback"}}'),
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO insight_issue_event (issue_id, event_kind, note, actor) "
            "VALUES (?, 'reported', 'migration feedback', 'gate')",
            (issue_id,),
        )
        row = connection.execute(
            "SELECT issue.status, issue.revision, event.event_kind, event.note "
            "FROM insight_issue AS issue JOIN insight_issue_event AS event "
            "ON event.issue_id = issue.id WHERE issue.source_claim_hash = ?",
            ("a" * 64,),
        ).fetchone()
        if row != ("open", 1, "reported", "migration feedback"):
            raise AssertionError(f"feedback migration data differs: {row!r}")
        try:
            connection.execute(
                "INSERT INTO insight_issue "
                "(project_id, target_kind, source_target_id, target_stable_key, "
                "source_publication_sequence, source_claim_hash, source_snapshot, status, revision, created_by) "
                "SELECT project_id, target_kind, source_target_id, target_stable_key, "
                "source_publication_sequence, source_claim_hash, source_snapshot, status, revision, created_by "
                "FROM insight_issue WHERE id = ?",
                (issue_id,),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError(
                "feedback migration accepted a duplicate tracked claim"
            )


def _redaction_probe(environment: dict[str, str], sentinels: list[str]) -> str:
    code = """
import os
from a_system.observability import configure_logging, log_event
configure_logging()
log_event(
    "redaction_probe",
    password=os.environ["P5_PASSWORD_SENTINEL"],
    nested={"authorization": "Bearer " + os.environ["P5_BEARER_SENTINEL"]},
    database_url="postgresql://operator:" + os.environ["P5_URL_SENTINEL"] + "@db/a_system",
)
"""
    output = _run([sys.executable, "-c", code], environment)
    if any(value in output for value in sentinels):
        raise AssertionError("structured logging exposed a sensitive sentinel")
    if output.count("[REDACTED]") < 3:
        raise AssertionError("structured logging did not mark redacted fields")
    return output


def _health_probe(environment: dict[str, str]) -> str:
    code = """
import json
import os
from fastapi.testclient import TestClient
from a_system.main import app
with TestClient(app) as client:
    live = client.get("/health/live")
    ready = client.get("/health/ready")
    session = client.get(
        "/api/v1/session?access_token=" + os.environ["P5_BEARER_SENTINEL"],
        headers={
            "Authorization": "Bearer " + os.environ["P5_BEARER_SENTINEL"],
            "Cookie": "a_session=" + os.environ["P5_COOKIE_SENTINEL"],
        },
    )
    print(json.dumps({"health_statuses": [live.status_code, ready.status_code, session.status_code]}))
"""
    output = _run([sys.executable, "-c", code], environment)
    if '"health_statuses": [200, 200, 200]' not in output:
        raise AssertionError("web health or session request failed")
    return output


def _lifespan_child(ready_path: Path) -> int:
    import asyncio

    from a_system.main import app

    async def serve() -> None:
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        async with app.router.lifespan_context(app):
            ready_path.write_text("ready\n", encoding="utf-8")
            await stop.wait()

    asyncio.run(serve())
    return 0


def main() -> int:
    sentinels = [
        "P5_DATABASE_PASSWORD_DO_NOT_LOG",
        "P5_BEARER_TOKEN_DO_NOT_LOG",
        "P5_COOKIE_TOKEN_DO_NOT_LOG",
        "P5_URL_PASSWORD_DO_NOT_LOG",
    ]
    with tempfile.TemporaryDirectory(
        prefix="a_system_operational_"
    ) as temporary_directory:
        workspace = Path(temporary_directory)
        database = workspace / "operational.sqlite3"
        artifacts = workspace / "artifacts"
        artifacts.mkdir()
        environment = os.environ.copy()
        environment.update(
            {
                "PYTHONPATH": str(REPOSITORY_ROOT / "backend"),
                "A_SYSTEM_ENVIRONMENT": "testing",
                "A_SYSTEM_DATABASE_URL": f"sqlite:///{database}",
                "A_SYSTEM_ARTIFACT_ROOT": str(artifacts),
                "A_SYSTEM_AUTO_CREATE_SCHEMA": "false",
                "A_SYSTEM_AUTH_MODE": "dev",
                "A_SYSTEM_SECRET_OPERATIONS_DB": json.dumps(
                    {"username": "operator", "password": sentinels[0]}
                ),
                "P5_PASSWORD_SENTINEL": sentinels[0],
                "P5_BEARER_SENTINEL": sentinels[1],
                "P5_COOKIE_SENTINEL": sentinels[2],
                "P5_URL_SENTINEL": sentinels[3],
            }
        )

        revisions: list[str] = []
        for arguments in (
            ("upgrade", "0001"),
            ("upgrade", "0002"),
            ("upgrade", "0003"),
            ("upgrade", "0004"),
            ("upgrade", "0005"),
            ("upgrade", "0006"),
            ("upgrade", "0007"),
            ("downgrade", "0005"),
            ("upgrade", "0007"),
            ("downgrade", "0003"),
            ("upgrade", "head"),
            ("downgrade", "base"),
            ("upgrade", "head"),
        ):
            _run([sys.executable, "-m", "alembic", *arguments], environment)
            revision = (
                "base" if arguments == ("downgrade", "base") else _revision(database)
            )
            revisions.append(revision)
            _assert_revision_schema(database, revision)
            if len(revisions) == 4:
                _seed_idempotency_aliases(database)
            elif len(revisions) == 5:
                _seed_and_assert_feedback(database)
            elif len(revisions) == 10:
                _assert_preserved_idempotency_aliases(database, "0003")
            elif len(revisions) == 11:
                _assert_preserved_idempotency_aliases(database, "0004")
        if revisions != [
            "0001",
            "0002",
            "0003",
            "0004",
            "0005",
            "0006",
            "0007",
            "0005",
            "0007",
            "0003",
            "0007",
            "base",
            "0007",
        ]:
            raise AssertionError(f"unexpected migration sequence: {revisions}")

        _redaction_probe(environment, sentinels)
        health_output = _health_probe(environment)
        ready_path = workspace / "lifespan.ready"
        process = subprocess.Popen(
            [sys.executable, __file__, "--lifespan-child", str(ready_path)],
            cwd=REPOSITORY_ROOT,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        logs = ""
        try:
            deadline = time.monotonic() + 10
            while not ready_path.exists() and time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        "lifespan process exited before startup completed"
                    )
                time.sleep(0.05)
            if not ready_path.exists():
                raise RuntimeError("lifespan process did not start within 10 seconds")
            process.send_signal(signal.SIGTERM)
            try:
                logs, _unused = process.communicate(timeout=10)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                logs, _unused = process.communicate(timeout=5)
                raise AssertionError(
                    "web process did not stop within 10 seconds"
                ) from exc
            if process.returncode != 0:
                raise AssertionError(f"web process exited with {process.returncode}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()

        combined = health_output + logs
        leaked = [value for value in sentinels if value in combined]
        if leaked:
            raise AssertionError(
                f"operational output exposed {len(leaked)} sensitive sentinels"
            )
        if '"event":"web_started"' not in logs or '"event":"web_stopping"' not in logs:
            raise AssertionError("graceful web lifecycle events are missing")

    result: dict[str, Any] = {
        "migration_revisions": revisions,
        "health_live": "ok",
        "health_ready": "ok",
        "graceful_shutdown_seconds": 10,
        "sensitive_values_exposed": 0,
    }
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--lifespan-child":
        raise SystemExit(_lifespan_child(Path(sys.argv[2])))
    raise SystemExit(main())
