"""按点账的最小单位限制组织、团队和成员可用点数。"""

from alembic import op

revision = "0071"
down_revision = "0070"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE customer_budget_version ADD COLUMN cap_centipoints bigint
        CHECK (cap_centipoints BETWEEN 1 AND 9000000000000000)
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM customer_budget_version WHERE cap_centipoints IS NOT NULL) THEN
                RAISE EXCEPTION 'point budget history prevents downgrade';
            END IF;
        END $$
    """)
    op.execute("ALTER TABLE customer_budget_version DROP COLUMN cap_centipoints")
