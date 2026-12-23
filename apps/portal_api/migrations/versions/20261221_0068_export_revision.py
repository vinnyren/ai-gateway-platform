"""异步导出记录实际生成时的账单版本。"""

from alembic import op

revision = "0068"
down_revision = "0067"


def upgrade() -> None:
    op.execute("ALTER TABLE billing_export ADD COLUMN revision integer CHECK(revision>0)")


def downgrade() -> None:
    op.execute("ALTER TABLE billing_export DROP COLUMN revision")
