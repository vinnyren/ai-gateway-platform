"""retention: pruned token spend, statement usage snapshot, prune indexes

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-14 02:00:00

usage_record 只留近 90 天（方案 11.3）：删除前把令牌消费累加到 api_token.pruned_spend_micros，
令牌累计限额不因清理而归零；月结账单出账时存下按模型的调用汇总，导出不再依赖明细。
已出的账单按现有明细回填汇总。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_token",
        sa.Column("pruned_spend_micros", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column(
        "monthly_statement",
        sa.Column("usage_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.execute(
        "UPDATE monthly_statement s SET usage_summary = coalesce(("
        " SELECT jsonb_agg(jsonb_build_object('model', u.model, 'calls', u.calls,"
        " 'bill_micros', u.bill) ORDER BY u.model) FROM ("
        "  SELECT model, count(*) AS calls, coalesce(sum(bill_micros), 0) AS bill"
        "  FROM usage_record r WHERE r.customer_org_id = s.customer_org_id"
        "  AND r.occurred_at >= s.period_start AND r.occurred_at < s.period_end"
        "  GROUP BY model) u), '[]'::jsonb)"
    )
    op.create_index("ix_usage_record_occurred", "usage_record", ["occurred_at"])
    op.create_index("ix_moderation_event_occurred", "moderation_event", ["occurred_at"])


def downgrade() -> None:
    op.drop_index("ix_moderation_event_occurred", table_name="moderation_event")
    op.drop_index("ix_usage_record_occurred", table_name="usage_record")
    op.drop_column("monthly_statement", "usage_summary")
    op.drop_column("api_token", "pruned_spend_micros")
