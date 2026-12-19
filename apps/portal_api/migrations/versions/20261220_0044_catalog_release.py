"""将目录曝光从隐式的定价变更分离。存量公开目录显式登记。"""

from alembic import op

revision = "0044"
down_revision = "0043"


def upgrade() -> None:
    op.execute("""
      CREATE TABLE catalog_release (
        model varchar(200) PRIMARY KEY, revision int NOT NULL DEFAULT 0,
        legacy boolean NOT NULL DEFAULT false, live jsonb, draft jsonb,
        status text NOT NULL DEFAULT 'idle', author text, reviewer text, message text, proof text,
        updated_at timestamptz NOT NULL DEFAULT now()
      )""")
    op.execute("""
      INSERT INTO catalog_release(model,legacy)
        SELECT key,true FROM jsonb_object_keys(
          (SELECT content->'models' FROM price_book ORDER BY version DESC LIMIT 1)
        ) AS key WHERE key NOT LIKE 'exp/%'
        AND NOT EXISTS (SELECT 1 FROM model_listing WHERE model=key AND hidden)
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM catalog_release WHERE revision>0)
        THEN RAISE EXCEPTION 'catalog publication history prevents downgrade'; END IF;
        DROP TABLE catalog_release;
    END $$""")
