"""为多服务商与 Gmail 接入扩展凭据格式及非数字同步游标字段。

Revision ID: 0007_gmail_provider_creds
Revises: 0006_user_token_version
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_gmail_provider_creds"
down_revision: Union[str, None] = "0006_user_token_version"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 account_credentials 新增凭据格式与过期时间列，为 sync_states 预留 remote_cursor 列。"""
    op.add_column(
        "account_credentials",
        sa.Column(
            "credential_format",
            sa.String(length=32),
            server_default=sa.text("'raw_secret'"),
            nullable=False,
        ),
    )
    op.add_column(
        "account_credentials",
        sa.Column(
            "token_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "sync_states",
        sa.Column(
            "remote_cursor",
            sa.String(length=255),
            nullable=True,
        ),
    )


def downgrade() -> None:
    """回滚 M6 凭据与游标扩展列，保留既有数据。"""
    op.drop_column("sync_states", "remote_cursor")
    op.drop_column("account_credentials", "token_expires_at")
    op.drop_column("account_credentials", "credential_format")
