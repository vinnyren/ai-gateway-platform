"""content retention: department switch and data keys

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12 21:00:00

content_key 的定义必须与 gw_contracts.content_archive.content_key 一致（有测试比对）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "department",
        sa.Column("retain_content", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_table(
        "content_key",
        sa.Column("principal_kind", sa.String(length=20), nullable=False),
        sa.Column("principal_id", sa.String(length=64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kek_id", sa.String(length=32), nullable=False),
        sa.Column("wrapped_dek", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("destroyed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(wrapped_dek IS NULL) = (destroyed_at IS NOT NULL)", name="ck_content_key_destroyed"
        ),
        sa.PrimaryKeyConstraint("principal_kind", "principal_id", "day"),
    )
    # 加密销毁任务按日期扫描
    op.create_index("ix_content_key_day", "content_key", ["day"])


def downgrade() -> None:
    op.drop_index("ix_content_key_day", table_name="content_key")
    op.drop_table("content_key")
    op.drop_column("department", "retain_content")
