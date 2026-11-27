"""Add default_ai_rules_initialized flag to workspaces

Revision ID: 0003_ai_rule_init_flag
Revises: 0002_m4_mail_mgmt_search
Create Date: 2026-11-27 14:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_ai_rule_init_flag"
down_revision: Union[str, None] = "0002_m4_mail_mgmt_search"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 workspaces 表新增默认 AI 拦截规则一次性初始化完成标志。"""
    op.add_column(
        "workspaces",
        sa.Column(
            "default_ai_rules_initialized",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """移除 workspaces 表的默认 AI 拦截规则初始化标志。"""
    op.drop_column("workspaces", "default_ai_rules_initialized")
