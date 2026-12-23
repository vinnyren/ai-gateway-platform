"""日终核对有差异时按组织挂起月结。"""

from alembic import op

revision = "0046"
down_revision = "0045"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE closing_hold (
            day date NOT NULL, org uuid NOT NULL REFERENCES customer_org(id),
            differences bigint NOT NULL CHECK(differences>0),
            absolute_delta numeric NOT NULL CHECK(absolute_delta>=0),
            checked_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(day,org)
        )
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM closing_hold) THEN
          RAISE EXCEPTION 'unresolved closing differences prevent downgrade';
        END IF;
        DROP TABLE closing_hold;
    END $$""")
