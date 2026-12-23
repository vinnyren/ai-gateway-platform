"""客户月结发票、支持工单、试运行点点套餐货架。"""

from alembic import op

revision = "0045"
down_revision = "0044"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE customer_invoice (
            id uuid PRIMARY KEY,
            org uuid NOT NULL REFERENCES customer_org(id),
            statement_id uuid NOT NULL REFERENCES monthly_statement(id),
            title varchar(160) NOT NULL,
            micros bigint NOT NULL CHECK (micros > 0 AND micros % 10000 = 0),
            status text NOT NULL CHECK (status IN (
                'requested','issued','rejected','reversing','reversed')),
            note text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX invoice_active_statement ON customer_invoice(statement_id)
        WHERE status NOT IN ('rejected','reversed')
    """)
    op.execute("""
        CREATE TABLE customer_invoice_receipt (
            reference varchar(100) PRIMARY KEY,
            invoice_id uuid NOT NULL REFERENCES customer_invoice(id),
            red boolean NOT NULL,
            micros bigint NOT NULL CHECK ((micros > 0 AND NOT red) OR (micros < 0 AND red)),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(invoice_id,red)
        )
    """)
    op.execute("""
        CREATE TABLE support_ticket (
            id uuid PRIMARY KEY,
            org uuid NOT NULL REFERENCES customer_org(id),
            subject varchar(120) NOT NULL,
            severity text NOT NULL CHECK (severity IN ('critical','high','normal')),
            status text NOT NULL CHECK (status IN ('open','working','resolved','closed')),
            call_id varchar(200),
            statement_id uuid REFERENCES monthly_statement(id),
            assignee uuid REFERENCES staff_account(id),
            approval_id uuid UNIQUE REFERENCES approval(id),
            created_at timestamptz NOT NULL DEFAULT now(),
            due_at timestamptz NOT NULL,
            responded_at timestamptz,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX support_team_queue ON support_ticket(org,updated_at DESC)")
    op.execute("""
        CREATE TABLE support_message (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            ticket uuid NOT NULL REFERENCES support_ticket(id),
            action text NOT NULL,
            from_staff boolean NOT NULL,
            note text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX support_message_thread ON support_message(ticket,id)")
    op.execute("""
        CREATE TABLE point_offer (
            id uuid PRIMARY KEY,
            name varchar(100) NOT NULL UNIQUE,
            model varchar(200) NOT NULL,
            unit text NOT NULL CHECK (unit IN ('requests','tokens','points')),
            quantity bigint NOT NULL CHECK (quantity > 0),
            price_micros bigint NOT NULL CHECK (price_micros >= 0),
            months integer NOT NULL CHECK (months IN (1,3,12)),
            trial_days integer NOT NULL CHECK (trial_days BETWEEN 0 AND 30),
            trial_quantity bigint NOT NULL CHECK (trial_quantity BETWEEN 0 AND quantity),
            retired boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE point_offer_order (
            org uuid NOT NULL,
            key text NOT NULL,
            offer uuid NOT NULL REFERENCES point_offer(id),
            action text NOT NULL CHECK (
                action IN ('trial','purchase','renew','upgrade','downgrade','cancel')),
            PRIMARY KEY(org,key),
            FOREIGN KEY(org,key) REFERENCES point_txn(org,key)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX one_offer_trial ON point_offer_order(org,offer)
        WHERE action='trial'
    """)
    op.execute("""
        CREATE TABLE billing_digest (
            org uuid PRIMARY KEY REFERENCES customer_org(id),
            frequency text NOT NULL CHECK (frequency IN ('none','daily','weekly','monthly')),
            changed_at timestamptz NOT NULL DEFAULT now(),
            last_delivery timestamptz,
            last_period date
        )
    """)
    op.execute("""
        CREATE TABLE billing_export (
            id uuid PRIMARY KEY,
            org uuid NOT NULL REFERENCES customer_org(id),
            statement_id uuid NOT NULL REFERENCES monthly_statement(id),
            created_at timestamptz NOT NULL DEFAULT now(),
            ready_at timestamptz,
            expires_at timestamptz,
            data bytea,
            failed boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("CREATE INDEX billing_export_org ON billing_export(org,created_at DESC)")
    for table in ("customer_invoice_receipt", "support_message", "point_offer_order"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM customer_invoice) OR EXISTS (SELECT 1 FROM support_ticket)
               OR EXISTS (SELECT 1 FROM point_offer) OR EXISTS (SELECT 1 FROM billing_digest)
               OR EXISTS (SELECT 1 FROM billing_export) THEN
                RAISE EXCEPTION 'customer commerce records prevent downgrade';
            END IF;
        END $$;
    """)
    for table in (
        "billing_digest",
        "billing_export",
        "point_offer_order",
        "point_offer",
        "support_message",
        "support_ticket",
        "customer_invoice_receipt",
        "customer_invoice",
    ):
        op.drop_table(table)
