"""Add storage_cleanup_tasks table for deferred zero-reference disk deletion retries

Revision ID: 0004_storage_cleanup_queue
Revises: 0003_ai_rule_init_flag
Create Date: 2026-11-27 20:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_storage_cleanup_queue"
down_revision: Union[str, None] = "0003_ai_rule_init_flag"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建磁盘文件延迟重试清理队列 storage_cleanup_tasks 表及查询索引。"""
    op.create_table(
        "storage_cleanup_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"], ["approvals.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_storage_cleanup_tasks_workspace_id",
        "storage_cleanup_tasks",
        ["workspace_id"],
    )
    op.create_index(
        "ix_storage_cleanup_tasks_approval_id",
        "storage_cleanup_tasks",
        ["approval_id"],
    )
    op.create_index(
        "ix_storage_cleanup_tasks_status",
        "storage_cleanup_tasks",
        ["status"],
    )
    op.create_index(
        "ix_storage_cleanup_tasks_status_created_at",
        "storage_cleanup_tasks",
        ["status", "created_at"],
    )


def downgrade() -> None:
    """删除 storage_cleanup_tasks 表及其索引。"""
    op.drop_index(
        "ix_storage_cleanup_tasks_status_created_at",
        table_name="storage_cleanup_tasks",
    )
    op.drop_index(
        "ix_storage_cleanup_tasks_status",
        table_name="storage_cleanup_tasks",
    )
    op.drop_index(
        "ix_storage_cleanup_tasks_approval_id",
        table_name="storage_cleanup_tasks",
    )
    op.drop_index(
        "ix_storage_cleanup_tasks_workspace_id",
        table_name="storage_cleanup_tasks",
    )
    op.drop_table("storage_cleanup_tasks")
