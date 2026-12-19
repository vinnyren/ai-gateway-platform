"""按主体与 UTC 日期冻结清理，登记和解除均关联审计。"""

from alembic import op

revision = "0030"
down_revision = "0029"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retention_hold (
            id BIGINT PRIMARY KEY REFERENCES audit_log(id),
            kind VARCHAR(16) NOT NULL CHECK (kind IN ('customer_org','department')),
            principal_id UUID NOT NULL,
            since DATE NOT NULL,
            until DATE NOT NULL CHECK (until >= since),
            release_id BIGINT UNIQUE REFERENCES audit_log(id)
        )
    """)
    op.execute("""
        CREATE INDEX retention_active ON retention_hold (kind, principal_id, since, until)
        WHERE release_id IS NULL
    """)

    op.execute("""
        CREATE TABLE retention_capture (
            event_id BIGINT REFERENCES audit_log(id),
            hold_id BIGINT NOT NULL REFERENCES retention_hold(id),
            source VARCHAR(16) NOT NULL CHECK (source IN ('request_trace','audit_log')),
            row_count BIGINT NOT NULL CHECK (row_count >= 0),
            sha256 CHAR(64) NOT NULL,
            payload BYTEA NOT NULL,
            PRIMARY KEY(event_id,source)
        )
    """)
    op.execute("REVOKE ALL ON retention_capture FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER retention_capture_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON retention_capture
        FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
    """)


def downgrade() -> None:
    op.drop_table("retention_capture")
    op.drop_table("retention_hold")
