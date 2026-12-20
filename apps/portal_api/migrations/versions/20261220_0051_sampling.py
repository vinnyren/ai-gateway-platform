"""客户正文授权采样，未批准的组织继续全量。"""

from alembic import op

revision = "0051"
down_revision = "0050b"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE customer_org
        ADD COLUMN content_sample_percent integer NOT NULL DEFAULT 100
        CHECK(content_sample_percent BETWEEN 1 AND 100),
        ADD COLUMN sample_until timestamptz,
        ADD CONSTRAINT sample_policy_complete
        CHECK((content_sample_percent=100)=(sample_until IS NULL))
    """)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE customer_org DROP CONSTRAINT sample_policy_complete, "
        "DROP COLUMN sample_until,DROP COLUMN content_sample_percent"
    )
