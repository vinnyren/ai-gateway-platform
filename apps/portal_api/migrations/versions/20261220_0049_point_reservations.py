"""按组织启用点点预扣、套餐约束与定价分批生效。"""

from alembic import op

revision = "0049"
down_revision = "0048b"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE point_archived (
            org uuid NOT NULL,
            key text NOT NULL,
            archived_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(org,key),
            FOREIGN KEY(org,key) REFERENCES point_txn(org,key)
        )
    """)
    op.execute("""
        CREATE TRIGGER point_archived_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON point_archived FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
    """)
    op.execute("""
        CREATE TABLE point_policy (
            org uuid PRIMARY KEY REFERENCES customer_org(id),
            revision int NOT NULL CHECK(revision>0),
            enabled boolean NOT NULL,
            fallback text NOT NULL CHECK(fallback IN ('points','points_cash','block','cash')),
            addon_first boolean NOT NULL,
            concurrency int NOT NULL CHECK(concurrency BETWEEN 0 AND 100000),
            rpm int NOT NULL CHECK(rpm BETWEEN 0 AND 1000000),
            synced int NOT NULL DEFAULT 0,
            observed_at timestamptz,
            held int NOT NULL DEFAULT 0,
            reserved jsonb NOT NULL DEFAULT '{}'
        )
    """)
    op.execute("""
        ALTER TABLE point_offer
        ADD COLUMN models text[] NOT NULL DEFAULT '{}',
        ADD COLUMN concurrency int NOT NULL DEFAULT 0 CHECK(concurrency BETWEEN 0 AND 100000),
        ADD COLUMN rpm int NOT NULL DEFAULT 0 CHECK(rpm BETWEEN 0 AND 1000000),
        ADD COLUMN addon_first boolean NOT NULL DEFAULT false,
        ADD COLUMN fallback text NOT NULL DEFAULT 'points'
            CHECK(fallback IN ('points','points_cash','block','cash'))
    """)
    op.execute("""
        CREATE TABLE price_release (
            version int PRIMARY KEY REFERENCES price_book(version),
            base int NOT NULL REFERENCES price_book(version),
            orgs uuid[] NOT NULL,
            starts timestamptz NOT NULL,
            ends timestamptz,
            CHECK(base<version AND (ends IS NULL OR ends>starts))
        )
    """)
    op.execute("""
        CREATE TRIGGER price_release_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON price_release FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM price_release) OR EXISTS(SELECT 1 FROM point_policy)
        OR EXISTS(SELECT 1 FROM point_archived)
        OR EXISTS(SELECT 1 FROM point_offer WHERE models <> '{}' OR concurrency>0
            OR rpm>0 OR addon_first OR fallback <> 'points') THEN
            RAISE EXCEPTION 'point policy or price release requires retention';
        END IF;
    END $$""")
    op.drop_table("price_release")
    op.drop_table("point_policy")
    op.drop_table("point_archived")
    op.execute("""
        ALTER TABLE point_offer DROP COLUMN models, DROP COLUMN concurrency,
            DROP COLUMN rpm, DROP COLUMN addon_first, DROP COLUMN fallback
    """)
