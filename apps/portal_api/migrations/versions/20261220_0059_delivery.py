"""值班邮件收件限于部署登记名，组织风险与账单回调保留独立回执。"""

from alembic import op

revision = "0059"
down_revision = "0057"


def upgrade() -> None:
    op.execute("ALTER TABLE duty_shift ADD send_mail boolean NOT NULL DEFAULT false")
    op.execute("""ALTER TABLE duty_receipt
        ADD mail_status text CHECK(mail_status IN ('pending','sent','failed','skipped')),
        ADD attempts integer NOT NULL DEFAULT 0,
        ADD next_attempt_at timestamptz,
        ADD mail_error text,
        ADD sent_at timestamptz""")
    op.execute("""CREATE INDEX duty_mail_due ON duty_receipt(next_attempt_at)
                  WHERE mail_status='pending'""")
    op.execute("""CREATE FUNCTION enqueue_duty_mail() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.medium='邮件' AND EXISTS(SELECT FROM duty_shift
                 WHERE id=NEW.shift_id AND send_mail) THEN
            NEW.mail_status='pending';
            NEW.next_attempt_at=now();
        END IF;
        RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER duty_mail BEFORE INSERT ON duty_receipt
                  FOR EACH ROW EXECUTE FUNCTION enqueue_duty_mail()""")
    op.execute("""ALTER TABLE billing_delivery
                  ADD checked_at timestamptz, ADD attempts integer NOT NULL DEFAULT 0,
                  ADD http_status integer""")
    op.execute("""ALTER TABLE risk_rule ADD external_media text[] NOT NULL
                 DEFAULT ARRAY['邮件','短信']""")
    op.execute("""CREATE TABLE risk_callback(
        id uuid PRIMARY KEY REFERENCES risk_event(notification_id),
        hook jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        status text NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','delivered','failed','expired')),
        checked_at timestamptz, attempts integer NOT NULL DEFAULT 0, http_status integer
    )""")
    op.execute("""CREATE INDEX risk_callback_due ON risk_callback(created_at)
                  WHERE status='pending'""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM risk_callback)
        OR EXISTS(SELECT FROM duty_shift WHERE send_mail)
        OR EXISTS(SELECT FROM billing_delivery WHERE attempts>0)
        OR EXISTS(SELECT FROM risk_rule WHERE external_media<>ARRAY['邮件','短信'])
        THEN RAISE EXCEPTION 'archive notification history before downgrade'; END IF; END $$""")
    op.drop_table("risk_callback")
    op.execute("ALTER TABLE risk_rule DROP external_media")
    op.execute("ALTER TABLE billing_delivery DROP checked_at, DROP attempts, DROP http_status")
    op.execute("DROP TRIGGER duty_mail ON duty_receipt")
    op.execute("DROP FUNCTION enqueue_duty_mail()")
    op.execute("""ALTER TABLE duty_receipt DROP mail_status, DROP attempts,
                  DROP next_attempt_at, DROP mail_error, DROP sent_at""")
    op.execute("ALTER TABLE duty_shift DROP send_mail")
