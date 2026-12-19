"""api_token 有效期

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-19 14:00:00

方案 6 的 api_token.expires_at：随 key 下发到 LiteLLM（duration → expires），到期由网关拒绝；
为空表示长期有效。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("api_token", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("api_token", "expires_at")
