"""api_token 来源 IP 白名单

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-19 12:00:00

方案 5.17 以「钩子校验令牌绑定 CIDR」替代 LiteLLM Enterprise 的 IP 白名单。allowed_cidrs 为规范化
后的网段列表，空表示不限来源；投影到 key metadata，由网关插件在 pre-call 校验。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_token",
        sa.Column(
            "allowed_cidrs",
            postgresql.ARRAY(sa.String(50)),
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("api_token", "allowed_cidrs")
