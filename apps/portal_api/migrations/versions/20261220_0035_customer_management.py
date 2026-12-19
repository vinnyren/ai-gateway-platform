"""门户客户归因、可选团队及版本化预算。"""

from alembic import op

revision = "0035"
down_revision = "0034"


def upgrade() -> None:
    op.execute("""ALTER TABLE customer_org
        ADD COLUMN attribution_alias varchar(100) UNIQUE,
        ADD COLUMN require_attribution boolean NOT NULL DEFAULT false""")
    op.execute("""CREATE TABLE customer_team (
        id uuid PRIMARY KEY,
        customer_org_id uuid NOT NULL REFERENCES customer_org(id),
        code varchar(100) NOT NULL,
        name varchar(100) NOT NULL,
        UNIQUE (customer_org_id, code),
        UNIQUE (customer_org_id, id))""")
    op.execute("""ALTER TABLE member
        ADD COLUMN attribution_alias varchar(100),
        ADD COLUMN customer_team_id uuid,
        ADD UNIQUE (customer_org_id, attribution_alias),
        ADD FOREIGN KEY (customer_org_id, customer_team_id)
            REFERENCES customer_team (customer_org_id, id)""")
    op.execute("""CREATE TABLE customer_budget_version (
        customer_org_id uuid NOT NULL REFERENCES customer_org(id),
        subject_id uuid NOT NULL,
        version integer NOT NULL CHECK (version > 0),
        period varchar(10) NOT NULL CHECK (period in ('daily', 'monthly')),
        cap_micros bigint CHECK (cap_micros > 0),
        rpm integer CHECK (rpm > 0),
        tpm integer CHECK (tpm > 0),
        webhook boolean NOT NULL,
        reset_at timestamptz,
        effective_at timestamptz NOT NULL,
        operation_id uuid NOT NULL UNIQUE,
        PRIMARY KEY(customer_org_id, subject_id, version))""")
    op.execute("ALTER TABLE usage_record ADD COLUMN budget_at timestamptz")
    op.execute("""CREATE INDEX ix_usage_budget_at ON usage_record
        (customer_org_id, coalesce(budget_at, occurred_at))""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM customer_budget_version)
        OR EXISTS (SELECT 1 FROM customer_team)
        OR EXISTS (SELECT 1 FROM customer_org WHERE attribution_alias IS NOT NULL)
        OR EXISTS (SELECT 1 FROM member WHERE attribution_alias IS NOT NULL)
      THEN RAISE EXCEPTION 'active customer management data prevents downgrade';
      END IF;
    END $$""")
    op.execute("ALTER TABLE usage_record DROP COLUMN budget_at")
    op.execute("DROP TABLE customer_budget_version")
    op.execute("ALTER TABLE member DROP COLUMN customer_team_id, DROP COLUMN attribution_alias")
    op.execute("DROP TABLE customer_team")
    op.execute(
        "ALTER TABLE customer_org DROP COLUMN require_attribution, DROP COLUMN attribution_alias"
    )
