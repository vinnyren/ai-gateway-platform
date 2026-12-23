"""计量行记录请求时的标签和点数快照，保留老数据的未知状态。"""

from alembic import op

revision = "0037"
down_revision = "0036"


def upgrade() -> None:
    op.execute("ALTER TABLE customer_budget_version ADD COLUMN tag varchar(64)")
    op.execute("""
        ALTER TABLE usage_record ADD COLUMN billing_tags text[] NOT NULL DEFAULT '{}',
                                 ADD COLUMN point_quote jsonb;
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM customer_budget_version WHERE tag IS NOT NULL)
           OR EXISTS (SELECT 1 FROM usage_record WHERE point_quote IS NOT NULL
                   OR cardinality(billing_tags) > 0) THEN
          RAISE EXCEPTION 'billing snapshots prevent downgrade';
        END IF;
        ALTER TABLE usage_record DROP COLUMN point_quote, DROP COLUMN billing_tags;
        ALTER TABLE customer_budget_version DROP COLUMN tag;
        END $$;
    """)
