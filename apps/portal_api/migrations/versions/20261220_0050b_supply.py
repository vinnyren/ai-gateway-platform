"""渠道准入、受控供应商采集、探针题集复核。"""

from alembic import op

revision = "0050b"
down_revision = "0050"


def upgrade() -> None:
    op.execute("ALTER TABLE provider_connection ADD COLUMN expires_at timestamptz")
    op.execute("""CREATE TABLE ticket_assessment(
        approval_id uuid PRIMARY KEY REFERENCES approval(id),
        ticket_id uuid NOT NULL REFERENCES support_ticket(id),
        org uuid NOT NULL REFERENCES customer_org(id),
        model text NOT NULL, channel_name text NOT NULL,
        first_failure timestamptz NOT NULL, last_failure timestamptz NOT NULL, report jsonb NOT NULL
    )""")
    op.execute("""CREATE INDEX ticket_assessment_overlap
        ON ticket_assessment(org,model,channel_name,first_failure,last_failure)""")
    op.execute("""CREATE TABLE channel_control(
        channel_id uuid PRIMARY KEY REFERENCES channel(id),
        revision integer NOT NULL DEFAULT 1, gated boolean NOT NULL DEFAULT false,
        admitted jsonb, policy jsonb NOT NULL DEFAULT '{}', sample jsonb,
        synchronized_at timestamptz, error text, adjustment jsonb NOT NULL DEFAULT '{}',
        suggestion jsonb, approval_id uuid REFERENCES approval(id)
    )""")
    op.execute("""CREATE TABLE probe_edit(
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        channel_id uuid NOT NULL REFERENCES channel(id),
        month text NOT NULL, item text NOT NULL, prompt text NOT NULL, expected int,
        phase text NOT NULL CHECK(phase IN ('review','final','approved','rejected')),
        author text NOT NULL, reviewer text, final_reviewer text,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE UNIQUE INDEX pending_probe_edit ON probe_edit(channel_id,month,item)
        WHERE phase IN ('review','final')""")
    op.execute("""CREATE INDEX published_probe_edit ON probe_edit(channel_id,month,id DESC)
        WHERE phase='approved'""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM channel_control)
        OR EXISTS(SELECT 1 FROM probe_edit) OR EXISTS(SELECT 1 FROM ticket_assessment)
        THEN RAISE EXCEPTION 'supply history prevents downgrade'; END IF; END $$""")
    op.execute("ALTER TABLE provider_connection DROP COLUMN expires_at")
    op.execute("DROP TABLE channel_control,probe_edit,ticket_assessment")
