"""Add soft delete columns, deletion tombstones, and pg_trgm search indexes

Revision ID: 0002_mail_management_and_search_indexes
Revises: 0001_initial_core_tables
Create Date: 2026-11-27 10:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_mail_management_and_search_indexes"
down_revision: Union[str, None] = "0001_initial_core_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    """判断当前迁移目标方言是否为 PostgreSQL（兼容离线 --sql 模式）。"""
    return op.get_context().dialect.name == "postgresql"


def upgrade() -> None:
    op.add_column(
        "mail_messages",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "mail_messages",
        sa.Column("deleted_reason", sa.String(length=64), nullable=True),
    )
    op.create_index("ix_mail_messages_deleted_at", "mail_messages", ["deleted_at"])
    op.create_index(
        "ix_mail_messages_ws_del_recv",
        "mail_messages",
        ["workspace_id", "deleted_at", "received_at"],
    )
    op.create_index(
        "ix_mail_messages_ws_acc_del_recv",
        "mail_messages",
        ["workspace_id", "account_id", "deleted_at", "received_at"],
    )

    op.create_table(
        "mail_deletion_tombstones",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("remote_key", sa.String(length=255), nullable=False),
        sa.Column("internet_message_id", sa.String(length=512), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"], ["email_accounts.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id", "remote_key", name="uq_tombstone_account_remote_key"
        ),
    )
    op.create_index(
        "ix_mail_deletion_tombstones_workspace_id",
        "mail_deletion_tombstones",
        ["workspace_id"],
    )
    op.create_index(
        "ix_mail_deletion_tombstones_account_id",
        "mail_deletion_tombstones",
        ["account_id"],
    )

    if _is_postgresql():
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        op.execute(
            "CREATE INDEX ix_mail_messages_subject_trgm "
            "ON mail_messages USING gin (subject gin_trgm_ops)"
        )
        op.execute(
            "CREATE INDEX ix_mail_messages_sender_trgm "
            "ON mail_messages USING gin (sender gin_trgm_ops)"
        )
        op.execute(
            "CREATE INDEX ix_mail_messages_body_text_trgm "
            "ON mail_messages USING gin (body_text gin_trgm_ops)"
        )
        op.execute(
            "CREATE INDEX ix_ai_analyses_summary_trgm "
            "ON ai_analyses USING gin (summary gin_trgm_ops)"
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute("DROP INDEX IF EXISTS ix_ai_analyses_summary_trgm")
        op.execute("DROP INDEX IF EXISTS ix_mail_messages_body_text_trgm")
        op.execute("DROP INDEX IF EXISTS ix_mail_messages_sender_trgm")
        op.execute("DROP INDEX IF EXISTS ix_mail_messages_subject_trgm")

    op.drop_index(
        "ix_mail_deletion_tombstones_account_id",
        table_name="mail_deletion_tombstones",
    )
    op.drop_index(
        "ix_mail_deletion_tombstones_workspace_id",
        table_name="mail_deletion_tombstones",
    )
    op.drop_table("mail_deletion_tombstones")

    op.drop_index("ix_mail_messages_ws_acc_del_recv", table_name="mail_messages")
    op.drop_index("ix_mail_messages_ws_del_recv", table_name="mail_messages")
    op.drop_index("ix_mail_messages_deleted_at", table_name="mail_messages")
    op.drop_column("mail_messages", "deleted_reason")
    op.drop_column("mail_messages", "deleted_at")
