"""本地试运行点数的补充策略。"""

from alembic import op

revision = "0047"
down_revision = "0046"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE point_refill (
            org uuid PRIMARY KEY REFERENCES customer_org(id), revision bigint NOT NULL,
            enabled boolean NOT NULL, threshold bigint NOT NULL CHECK(threshold>0),
            amount bigint NOT NULL CHECK(amount>0), daily bigint NOT NULL CHECK(daily>=amount),
            version integer NOT NULL REFERENCES price_book(version),
            checked_at timestamptz, outcome varchar(120)
        )
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM point_refill WHERE enabled) THEN
        RAISE EXCEPTION 'disable automatic refill before downgrade';
      END IF;
      DROP TABLE point_refill;
    END $$""")
