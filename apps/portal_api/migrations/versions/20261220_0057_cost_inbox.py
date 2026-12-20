"""内部成本报表按身份与部门订阅，站内保留最新一期。"""

from alembic import op

revision = "0057"
down_revision = "0056"


def upgrade() -> None:
    op.execute("""CREATE TABLE cost_inbox (
        department_id uuid REFERENCES department(id) NOT NULL,
        realm text NOT NULL,subject text NOT NULL,
        cadence text NOT NULL CHECK(cadence IN ('week','month')),
        due date NOT NULL,delivered timestamptz,report jsonb,
        PRIMARY KEY(department_id,realm,subject,cadence)
    )""")
    op.execute("CREATE INDEX cost_due ON cost_inbox(due)")


def downgrade() -> None:
    op.execute("DROP TABLE cost_inbox")
