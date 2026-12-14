"""price book

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13 16:00:00

价目表版本：经审批发布、发布即不可变（方案 5.6、ADR-0008）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_book",
        sa.Column("version", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("maker", sa.String(length=255), nullable=False),
        sa.Column("checker", sa.String(length=255), nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version > 0", name="price_book_version_positive"),
        sa.CheckConstraint("checker <> maker", name="price_book_maker_is_not_checker"),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("version"),
        sa.UniqueConstraint("approval_id"),
    )
    # 发布即不可变：已结算的账单引用版本号复算，版本内容一旦改动就无法复算
    op.execute(
        """
        CREATE FUNCTION price_book_immutable() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'price_book versions are immutable';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER price_book_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON price_book
            FOR EACH STATEMENT EXECUTE FUNCTION price_book_immutable()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER price_book_immutable ON price_book")
    op.execute("DROP FUNCTION price_book_immutable()")
    op.drop_table("price_book")
