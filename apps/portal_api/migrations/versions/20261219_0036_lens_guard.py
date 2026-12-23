"""智能观测的处置凭证和通过审批的模型护栏，版本号按模型递增。"""

from alembic import op

revision = "0036"
down_revision = "0035"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE lens_decision (
            fingerprint VARCHAR(64) PRIMARY KEY,
            evidence JSONB NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            approval_id UUID UNIQUE REFERENCES approval(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE lens_guard (
            model VARCHAR(96) NOT NULL,
            version INT NOT NULL CHECK (version > 0),
            rules JSONB NOT NULL,
            approval_id UUID NOT NULL UNIQUE REFERENCES approval(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY(model,version)
        )
    """)
    for table in ("lens_decision", "lens_guard"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM lens_decision) THEN
          RAISE EXCEPTION 'archive Lens decisions and retire deployed policies before downgrade';
        END IF;
    END $$""")
    op.drop_table("lens_guard")
    op.drop_table("lens_decision")
