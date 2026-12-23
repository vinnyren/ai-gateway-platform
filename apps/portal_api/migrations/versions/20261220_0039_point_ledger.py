"""点点试运行分账。与现金钱包分离，批次、计量与原始汇率均只追加。"""

from alembic import op

revision = "0039"
down_revision = "0038"

_TABLES = ("point_rate", "point_txn", "point_batch", "point_entry", "point_funds", "point_rounding")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE point_rate (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            since_version integer UNIQUE NOT NULL REFERENCES price_book(version),
            rate integer NOT NULL CHECK (rate BETWEEN 1 AND 1000000)
        )
    """)
    op.execute("""
        INSERT INTO point_rate (since_version, rate)
        SELECT version, rate FROM (
            SELECT *, lag(rate) OVER (ORDER BY version) AS previous FROM (
                SELECT version, coalesce((content->'points'->>'points_per_yuan')::int, 100) rate
                FROM price_book
            ) AS prices
        ) AS changes WHERE previous IS DISTINCT FROM rate ORDER BY version
    """)
    op.execute("""
        CREATE FUNCTION point_rate_publish() RETURNS trigger AS $$
        DECLARE next_rate integer := coalesce(
            (NEW.content->'points'->>'points_per_yuan')::int, 100);
        BEGIN
            IF (SELECT rate FROM point_rate ORDER BY since_version DESC LIMIT 1)
                IS DISTINCT FROM next_rate THEN
                INSERT INTO point_rate (since_version,rate) VALUES (NEW.version,next_rate);
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER point_rate_version AFTER INSERT ON price_book
        FOR EACH ROW EXECUTE FUNCTION point_rate_publish()
    """)
    op.execute("""
        CREATE TABLE point_txn (
            seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
            org uuid NOT NULL REFERENCES customer_org(id),
            key text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('paid','gift','plan','addon','renew','upgrade',
                    'downgrade','cancel','expiry','refund','usage','trial')),
            at timestamptz NOT NULL,
            version integer NOT NULL REFERENCES price_book(version),
            rate_id bigint NOT NULL REFERENCES point_rate(id),
            body jsonb NOT NULL,
            quote jsonb,
            PRIMARY KEY (org,key)
        )
    """)
    op.execute("CREATE INDEX point_txn_time ON point_txn(org,at DESC)")
    op.execute("""
        CREATE TABLE point_batch (
            org uuid NOT NULL,
            id text NOT NULL,
            source text NOT NULL CHECK (source IN ('plan','addon','gift','paid')),
            unit text NOT NULL CHECK (unit IN ('points','requests','tokens')),
            quantity bigint NOT NULL CHECK (quantity > 0),
            price_micros bigint NOT NULL CHECK (price_micros >= 0),
            starts timestamptz NOT NULL,
            expires timestamptz,
            models text[] NOT NULL,
            PRIMARY KEY (org,id),
            FOREIGN KEY (org,id) REFERENCES point_txn(org,key),
            CHECK ((expires IS NULL) = (source = 'paid')),
            CHECK (expires IS NULL OR expires > starts),
            CHECK (source IN ('plan','addon') OR unit = 'points')
        )
    """)
    op.execute("""
        CREATE TABLE point_entry (
            org uuid NOT NULL,
            key text NOT NULL,
            batch text NOT NULL,
            units bigint NOT NULL CHECK (units <> 0),
            covered bigint NOT NULL DEFAULT 0 CHECK (covered >= 0),
            PRIMARY KEY (org,key,batch),
            FOREIGN KEY (org,key) REFERENCES point_txn(org,key),
            FOREIGN KEY (org,batch) REFERENCES point_batch(org,id)
        )
    """)
    op.execute("CREATE INDEX point_entry_batch ON point_entry(org,batch)")
    op.execute("""
        CREATE TABLE point_funds (
            org uuid NOT NULL,
            key text NOT NULL,
            micros bigint NOT NULL,
            PRIMARY KEY (org,key),
            FOREIGN KEY (org,key) REFERENCES point_txn(org,key)
        )
    """)
    op.execute("""
        CREATE TABLE point_rounding (
            org uuid NOT NULL,
            key text NOT NULL,
            residue numeric NOT NULL CHECK (abs(residue) < 0.01),
            PRIMARY KEY (org,key),
            FOREIGN KEY (org,key) REFERENCES point_txn(org,key)
        )
    """)
    for table in _TABLES:
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """)
    op.execute("""
        CREATE TABLE point_check (
            org uuid NOT NULL REFERENCES customer_org(id),
            day date NOT NULL,
            mismatches integer NOT NULL,
            checked_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (org,day)
        )
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM point_txn) THEN
                RAISE EXCEPTION 'point transactions prevent downgrade';
            END IF;
        END $$;
    """)
    op.execute("DROP TRIGGER point_rate_version ON price_book")
    op.execute("DROP FUNCTION point_rate_publish()")
    op.drop_table("point_check")
    for table in reversed(_TABLES):
        op.drop_table(table)
