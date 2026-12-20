"""组合模型分摊与存量套餐下架折算清单。"""

from alembic import op

revision = "0049b"
down_revision = "0049"


def upgrade() -> None:
    op.execute("""
      CREATE TABLE bundle_manifest(
        model text PRIMARY KEY REFERENCES catalog_release(model), config jsonb NOT NULL
      )
    """)
    op.execute("""
      CREATE TABLE bundle_settlement(
        settle_key text PRIMARY KEY, model text NOT NULL, version text NOT NULL,
        price_version int NOT NULL REFERENCES price_book(version),
        at timestamptz NOT NULL, mode text NOT NULL,
        fixed_micros bigint NOT NULL CHECK(fixed_micros>=0),
        sale_micros bigint NOT NULL CHECK(sale_micros>=0),
        revenue_micros bigint CHECK(revenue_micros>=0),
        cost_micros bigint CHECK(cost_micros>=0),
        margin_micros bigint GENERATED ALWAYS AS (revenue_micros-cost_micros) STORED,
        threshold_bps int NOT NULL CHECK(threshold_bps BETWEEN -10000 AND 0),
        stages jsonb NOT NULL, warning text, proposed_micros bigint
      )
    """)
    op.execute("CREATE INDEX bundle_report ON bundle_settlement(model,at DESC)")
    op.execute("""
      CREATE TABLE catalog_transition(
        subscription uuid PRIMARY KEY REFERENCES plan_subscription(id),
        model text NOT NULL, successor text NOT NULL, replacement text NOT NULL,
        remaining_micros bigint NOT NULL CHECK(remaining_micros>=0),
        price_micros bigint NOT NULL CHECK(price_micros>=0),
        at timestamptz NOT NULL DEFAULT now()
      )
    """)
    for table in ("bundle_settlement", "catalog_transition"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
            ON {table} FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM bundle_settlement) OR EXISTS(SELECT 1 FROM catalog_transition)
        OR EXISTS(SELECT 1 FROM bundle_manifest) THEN
            RAISE EXCEPTION 'bundle accounting and transition records require retention';
        END IF;
    END $$""")
    op.drop_table("bundle_manifest")
    op.drop_table("catalog_transition")
    op.drop_table("bundle_settlement")
