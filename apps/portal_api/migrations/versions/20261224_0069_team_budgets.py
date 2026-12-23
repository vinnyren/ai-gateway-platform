"""团队预算按稳定的团队 UUID 计量，保留预扣时的归属。"""

from alembic import op

revision = "0069"
down_revision = "0068"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE customer_budget_version
          ADD COLUMN is_team boolean NOT NULL DEFAULT false,
          ADD CONSTRAINT ck_customer_team_budget
              CHECK (NOT is_team OR (tag IS NULL AND subject_id <> customer_org_id))
    """)
    # 不关联当前团队外键。转组、删除空团队都不能改写历史或阻止迟到结算。
    op.execute("ALTER TABLE usage_record ADD COLUMN budget_team_id uuid")
    op.execute("""
        CREATE INDEX ix_usage_team_budget ON usage_record
          (customer_org_id, budget_team_id, coalesce(budget_at, occurred_at))
          WHERE budget_team_id IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT FROM customer_budget_version WHERE is_team)
             OR EXISTS (SELECT FROM usage_record WHERE budget_team_id IS NOT NULL) THEN
            RAISE EXCEPTION 'team budget history prevents downgrade';
          END IF;
        END $$
    """)
    op.execute("ALTER TABLE usage_record DROP COLUMN budget_team_id")
    op.execute("ALTER TABLE customer_budget_version DROP COLUMN is_team")
