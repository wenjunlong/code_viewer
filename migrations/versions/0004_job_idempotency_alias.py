"""Preserve every accepted job idempotency key.

Revision ID: 0004
Revises: 0003
"""

import json
from collections import defaultdict

import sqlalchemy as sa
from a_system.models import IdType, JsonType
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None
ALIAS_PROGRESS_KEY = "_job_idempotency_aliases"


def _table(schema: str | None, name: str) -> str:
    return f"{schema}.{name}" if schema is not None else name


def _update_progress(bind, table: str, job_id: int, progress: dict) -> None:  # type: ignore[no-untyped-def]
    statement = sa.text(f"UPDATE {table} SET progress = :progress WHERE id = :job_id").bindparams(
        sa.bindparam("progress", type_=JsonType)
    )
    bind.execute(statement, {"progress": progress, "job_id": job_id})


def _restore_preserved_aliases(bind, schema: str | None) -> None:  # type: ignore[no-untyped-def]
    job_table = _table(schema, "analysis_job")
    alias_table = _table(schema, "job_idempotency_key")
    rows = bind.execute(
        sa.text(
            f"SELECT id, project_id, idempotency_key, progress FROM {job_table}"
        )
    ).mappings()
    for row in rows:
        progress = row["progress"]
        if isinstance(progress, str):
            progress = json.loads(progress)
        progress = dict(progress or {})
        preserved = progress.pop(ALIAS_PROGRESS_KEY, [])
        existing = {
            value[0]
            for value in bind.execute(
                sa.text(
                    f"SELECT idempotency_key FROM {alias_table} WHERE project_id = :project_id"
                ),
                {"project_id": row["project_id"]},
            )
        }
        for key in preserved:
            if key in existing:
                continue
            bind.execute(
                sa.text(
                    f"INSERT INTO {alias_table} (project_id, idempotency_key, job_id) "
                    "VALUES (:project_id, :idempotency_key, :job_id)"
                ),
                {
                    "project_id": row["project_id"],
                    "idempotency_key": key,
                    "job_id": row["id"],
                },
            )
        if preserved:
            _update_progress(bind, job_table, row["id"], progress)


def _preserve_aliases(bind, schema: str | None) -> None:  # type: ignore[no-untyped-def]
    job_table = _table(schema, "analysis_job")
    alias_table = _table(schema, "job_idempotency_key")
    aliases: dict[int, list[str]] = defaultdict(list)
    for row in bind.execute(
        sa.text(f"SELECT job_id, idempotency_key FROM {alias_table} ORDER BY idempotency_key")
    ):
        aliases[int(row[0])].append(str(row[1]))
    for job_id, keys in aliases.items():
        progress = bind.execute(
            sa.text(f"SELECT progress FROM {job_table} WHERE id = :job_id"),
            {"job_id": job_id},
        ).scalar_one()
        if isinstance(progress, str):
            progress = json.loads(progress)
        value = dict(progress or {})
        value[ALIAS_PROGRESS_KEY] = keys
        _update_progress(bind, job_table, job_id, value)


def upgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "meta"
    job_project_ref = "analysis_job.project_id" if schema is None else "meta.analysis_job.project_id"
    job_id_ref = "analysis_job.id" if schema is None else "meta.analysis_job.id"
    with op.batch_alter_table("analysis_job", schema=schema) as batch:
        batch.create_unique_constraint(
            "analysis_job_project_id_id_key", ["project_id", "id"]
        )
    op.create_table(
        "job_idempotency_key",
        sa.Column("project_id", IdType, nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("job_id", IdType, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "job_id"],
            [job_project_ref, job_id_ref],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("project_id", "idempotency_key"),
        sa.CheckConstraint(
            "length(idempotency_key) >= 8 AND length(idempotency_key) <= 200"
        ),
        schema=schema,
    )
    op.create_index(
        "job_idempotency_key_job_idx",
        "job_idempotency_key",
        ["job_id"],
        schema=schema,
    )
    op.execute(
        sa.text(
            """
            INSERT INTO meta.job_idempotency_key (project_id, idempotency_key, job_id)
            SELECT project_id, idempotency_key, id
            FROM meta.analysis_job
            WHERE idempotency_key IS NOT NULL
            """
            if schema is not None
            else """
            INSERT INTO job_idempotency_key (project_id, idempotency_key, job_id)
            SELECT project_id, idempotency_key, id
            FROM analysis_job
            WHERE idempotency_key IS NOT NULL
            """
        )
    )
    _restore_preserved_aliases(op.get_bind(), schema)


def downgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "meta"
    _preserve_aliases(op.get_bind(), schema)
    op.drop_index(
        "job_idempotency_key_job_idx",
        table_name="job_idempotency_key",
        schema=schema,
    )
    op.drop_table("job_idempotency_key", schema=schema)
    with op.batch_alter_table("analysis_job", schema=schema) as batch:
        batch.drop_constraint("analysis_job_project_id_id_key", type_="unique")
