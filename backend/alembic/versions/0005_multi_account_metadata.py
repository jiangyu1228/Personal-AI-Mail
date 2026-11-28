"""为邮箱账号增加展示字段和工作区默认发件设置。

Revision ID: 0005_multi_account_metadata
Revises: 0004_storage_cleanup_queue
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_multi_account_metadata"
down_revision: Union[str, None] = "0004_storage_cleanup_queue"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """增加兼容旧记录的元数据，限制同一工作区最多一个默认发件账号。"""
    op.add_column("email_accounts", sa.Column("display_name", sa.String(120), nullable=True))
    op.add_column("email_accounts", sa.Column("color_tag", sa.String(32), nullable=True))
    op.add_column(
        "email_accounts",
        sa.Column("is_default_sender", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    is_default_sender = sa.column("is_default_sender", sa.Boolean()).is_(True)
    op.create_index(
        "uq_email_accounts_workspace_default_sender",
        "email_accounts",
        ["workspace_id"],
        unique=True,
        postgresql_where=is_default_sender,
        sqlite_where=is_default_sender,
    )


def downgrade() -> None:
    """移除默认发件索引及新增字段，保留原有账号记录。"""
    op.drop_index("uq_email_accounts_workspace_default_sender", table_name="email_accounts")
    op.drop_column("email_accounts", "is_default_sender")
    op.drop_column("email_accounts", "color_tag")
    op.drop_column("email_accounts", "display_name")
