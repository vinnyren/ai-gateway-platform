"""质量标注、评分路由仿真、价格复核依据和策略效果记录。"""

from alembic import op

revision = "0050c"
down_revision = "0050b"


def upgrade() -> None:
    op.execute("""CREATE TABLE lens_label(
       id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
       evaluation bigint NOT NULL REFERENCES lens_eval(id),
       item bigint NOT NULL REFERENCES lens_case(id),
       channel_id uuid NOT NULL REFERENCES channel(id),
       automated int NOT NULL CHECK(automated IN (0,100)),
       score int NOT NULL CHECK(score BETWEEN 0 AND 100),
       actor text NOT NULL, reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
       UNIQUE(evaluation,item)
    )""")
    op.execute("""CREATE INDEX lens_label_time ON lens_label(channel_id,created_at)""")
    op.execute("""CREATE TABLE lens_rating(
       simulation_id bigint PRIMARY KEY REFERENCES audit_log(id), channel_id uuid NOT NULL
       REFERENCES channel(id), evidence jsonb NOT NULL,
       created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TABLE lens_price(
       approval_id uuid PRIMARY KEY REFERENCES approval(id), evidence jsonb NOT NULL,
       created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TABLE lens_effect(
       id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
       approval_id uuid NOT NULL REFERENCES approval(id), report jsonb NOT NULL,
       actor text NOT NULL, reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE INDEX lens_effect_history ON lens_effect(approval_id,id DESC)""")
    op.execute("""CREATE TABLE lens_trace_scope(
        trace_id varchar(32) PRIMARY KEY, tenant_ref varchar(16) NOT NULL,
        gateway_ref varchar(32), created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TABLE lens_download(
       approval_id uuid PRIMARY KEY REFERENCES approval(id),
       created_at timestamptz NOT NULL DEFAULT now()
    )""")
    for table in ("label", "rating", "price", "effect", "trace_scope", "download"):
        op.execute(f"""CREATE TRIGGER lens_{table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
            ON lens_{table} FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()""")


def downgrade() -> None:
    for table in ("label", "rating", "price", "effect", "trace_scope", "download"):
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT 1 FROM lens_{table}) THEN
         RAISE EXCEPTION 'archive Lens evidence before downgrade'; END IF; END $$""")
        op.drop_table("lens_" + table)
