"""为用户增加令牌版本号，使修改密码后旧 Access / Refresh Token 立即失效。

Revision ID: 0006_user_token_version
Revises: 0005_multi_account_metadata
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_user_token_version"
down_revision: Union[str, None] = "0005_multi_account_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 users 表新增默认值为 1 的 token_version 列，兼容既有账号。"""
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """移除 token_version 列，保留原有用户记录。"""
    op.drop_column("users", "token_version")
