"""Add the explicit repository database binding.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    schema = None if bind.dialect.name == "sqlite" else "meta"
    columns = {
        item["name"]
        for item in sa.inspect(bind).get_columns("repository", schema=schema)
    }
    if "database_connection_id" in columns:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("repository", schema=schema) as batch_op:
            batch_op.add_column(
                sa.Column("database_connection_id", sa.BigInteger(), nullable=True)
            )
            batch_op.create_foreign_key(
                "repository_database_connection_fk",
                "db_connection",
                ["database_connection_id"],
                ["id"],
                ondelete="SET NULL",
            )
        return
    op.add_column(
        "repository",
        sa.Column("database_connection_id", sa.BigInteger(), nullable=True),
        schema="meta",
    )
    op.create_foreign_key(
        "repository_database_connection_fk",
        "repository",
        "db_connection",
        ["database_connection_id"],
        ["id"],
        source_schema="meta",
        referent_schema="meta",
        ondelete="SET NULL",
    )


def downgrade() -> None:
    bind = op.get_bind()
    schema = None if bind.dialect.name == "sqlite" else "meta"
    columns = {
        item["name"]
        for item in sa.inspect(bind).get_columns("repository", schema=schema)
    }
    if "database_connection_id" not in columns:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("repository", schema=schema) as batch_op:
            batch_op.drop_column("database_connection_id")
        return
    foreign_keys = sa.inspect(bind).get_foreign_keys("repository", schema=schema)
    constraint_names = {
        item["name"]
        for item in foreign_keys
        if item.get("name")
        and item.get("constrained_columns") == ["database_connection_id"]
    }
    for constraint_name in constraint_names:
        op.drop_constraint(
            constraint_name,
            "repository",
            schema="meta",
            type_="foreignkey",
        )
    op.drop_column("repository", "database_connection_id", schema="meta")
