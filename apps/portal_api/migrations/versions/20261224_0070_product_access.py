"""组织、团队及成员的产品白名单。NULL 继承，空列表拒绝。"""

from alembic import op

revision = "0070"
down_revision = "0069"
_TABLES = ("customer_org", "customer_team", "member")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"""
            ALTER TABLE {table}
              ADD COLUMN product_models varchar(200)[],
              ADD COLUMN product_version integer NOT NULL DEFAULT 0
        """)

    # 同一次调用可能由多个批次共同抵扣。先按组织和结算键合并，避免放大调用次数和成本。
    op.execute("""
        CREATE VIEW point_usage_debit AS
        SELECT t.org,t.key,
            round(coalesce(-sum(e.units) FILTER (WHERE b.unit='points'),0)/100,2) AS points,
            coalesce(-sum(e.units) FILTER (WHERE b.unit='requests'),0) AS requests,
            coalesce(-sum(e.units) FILTER (WHERE b.unit='tokens'),0) AS tokens
        FROM point_txn t
        LEFT JOIN point_entry e ON (e.org,e.key)=(t.org,t.key)
        LEFT JOIN point_batch b ON (b.org,b.id)=(e.org,e.batch)
        WHERE t.kind='usage'
        GROUP BY t.org,t.key
    """)


def downgrade() -> None:
    op.execute("DROP VIEW point_usage_debit")
    for table in _TABLES:
        op.execute(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM {table} WHERE product_models IS NOT NULL) THEN
                    RAISE EXCEPTION 'clear active product restrictions before downgrade';
                END IF;
            END $$
        """)
        op.execute(f"ALTER TABLE {table} DROP COLUMN product_models, DROP COLUMN product_version")
