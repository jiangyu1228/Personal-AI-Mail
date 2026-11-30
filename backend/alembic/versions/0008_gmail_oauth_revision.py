"""记录工作区和邮箱账号的 Gmail OAuth 授权版本。

Revision ID: 0008_gmail_oauth_revision
Revises: 0007_gmail_provider_creds
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0008_gmail_oauth_revision"
down_revision: str | None = "0007_gmail_provider_creds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """以版本 0 为既有数据起点，保留账号与凭据。"""
    op.add_column(
        "workspaces",
        sa.Column("oauth_authorization_revision", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "email_accounts",
        sa.Column("oauth_authorization_revision", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    """移除授权版本字段。"""
    op.drop_column("email_accounts", "oauth_authorization_revision")
    op.drop_column("workspaces", "oauth_authorization_revision")
