"""保留按结算键登记的逐笔采购账单版本。"""

from alembic import op

revision = "0065"
down_revision = "0064"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE supplier_charge (
            reference varchar(200) NOT NULL,
            revision integer NOT NULL CHECK(revision>0),
            channel varchar(200) NOT NULL,
            supplier_line varchar(96) NOT NULL,
            amount bigint NOT NULL CHECK(amount>=0),
            submitted_by text NOT NULL,
            submitted_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(reference,revision),
            UNIQUE(channel,supplier_line)
        )
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM supplier_charge) THEN
        RAISE EXCEPTION 'supplier evidence prevents downgrade';
      END IF;
      DROP TABLE supplier_charge;
    END $$""")
