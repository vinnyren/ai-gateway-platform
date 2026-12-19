"""供应商连接、配额池、模型契约和渠道发布状态。"""

from alembic import op

revision = "0030"
down_revision = "0029"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE provider_connection (
            id uuid PRIMARY KEY, name varchar(64) NOT NULL UNIQUE,
            provider varchar(64) NOT NULL, base_url varchar(500) NOT NULL,
            compliance_level varchar(32) NOT NULL,
            secret_kek varchar(64) NOT NULL, secret_sealed bytea NOT NULL,
            revision integer NOT NULL CHECK (revision > 0)
        )
    """)
    op.execute("""
        CREATE TABLE quota_pool (
            id uuid PRIMARY KEY, name varchar(64) NOT NULL UNIQUE,
            connection_id uuid NOT NULL REFERENCES provider_connection(id),
            rpm integer NOT NULL CHECK (rpm > 0), tpm integer NOT NULL CHECK (tpm > 0),
            UNIQUE (id, connection_id)
        )
    """)
    op.execute("""
        CREATE TABLE release_contract (
            name varchar(64) PRIMARY KEY, kind varchar(16) NOT NULL,
            dimensions integer, max_documents integer, unit varchar(16) NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE release_binding (
            channel_id uuid PRIMARY KEY REFERENCES channel(id),
            connection_id uuid NOT NULL REFERENCES provider_connection(id),
            pool_id uuid NOT NULL REFERENCES quota_pool(id),
            contract varchar(64) NOT NULL REFERENCES release_contract(name),
            price_version integer REFERENCES price_book(version),
            revision integer NOT NULL CHECK (revision > 0),
            stage varchar(16) NOT NULL
                CHECK (stage IN ('stable','group','canary','live','rollback')),
            previous_model varchar(200), candidate varchar(200),
            test_group varchar(64), percent integer NOT NULL CHECK (percent BETWEEN 0 AND 10),
            trial jsonb, observed jsonb, read_at timestamptz,
            FOREIGN KEY (pool_id,connection_id) REFERENCES quota_pool(id,connection_id)
        )
    """)


def downgrade() -> None:
    for table in ("release_binding", "release_contract", "quota_pool", "provider_connection"):
        op.drop_table(table)
