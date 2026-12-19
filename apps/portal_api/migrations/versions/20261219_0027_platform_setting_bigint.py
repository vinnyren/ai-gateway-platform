"""平台整数设置兼容微元金额，覆盖单日上限接口允许的 0 到 10^17 微元。

降级若存在超出 int32 的值，PostgreSQL 会拒绝转换并回滚，不能静默截断限额。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("platform_setting", "value", existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade() -> None:
    op.alter_column("platform_setting", "value", existing_type=sa.BigInteger(), type_=sa.Integer())
