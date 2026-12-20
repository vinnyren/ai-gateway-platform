"""值班路由、组织分级提醒、渠道预案。本地接收箱与生产投递分开存证。"""

from alembic import op

revision = "0050"
down_revision = "0049b"


def upgrade() -> None:
    op.execute("""CREATE TABLE duty_shift(
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL,
        primary_name text NOT NULL, backup_name text NOT NULL,
        media text[] NOT NULL, cancelled_at timestamptz,
        CHECK(starts_at < ends_at AND primary_name <> backup_name),
        CHECK(cardinality(media)>0 AND media <@ ARRAY['IM','邮件','电话','Webhook'])
    )""")
    op.execute("""CREATE TABLE duty_receipt(
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        shift_id bigint REFERENCES duty_shift(id),
        source text NOT NULL, event_key text NOT NULL, level text NOT NULL,
        summary text NOT NULL, recipient text NOT NULL, medium text NOT NULL,
        received_at timestamptz NOT NULL DEFAULT now(), confirmed_by text,
        confirmed_at timestamptz,
        UNIQUE(source,event_key,level,recipient,medium)
    )""")
    op.execute("""CREATE FUNCTION dispatch_duty(
        src text, event_id text, severity text, message text
    ) RETURNS void LANGUAGE plpgsql AS $$
    DECLARE duty duty_shift;
    BEGIN
        SELECT * INTO duty FROM duty_shift
          WHERE cancelled_at IS NULL AND now() >= starts_at AND now() < ends_at
          ORDER BY id DESC LIMIT 1;
        INSERT INTO duty_receipt(shift_id,source,event_key,level,summary,recipient,medium)
        SELECT duty.id,src,event_id,severity,message,name,method
        FROM unnest(ARRAY[coalesce(duty.primary_name,'公共值班箱'),
                          CASE WHEN severity='P1' THEN duty.backup_name END]) names(name)
        CROSS JOIN unnest(coalesce(duty.media, ARRAY['站内信'])) methods(method)
        WHERE name IS NOT NULL ON CONFLICT DO NOTHING;
    END $$""")
    op.execute("""CREATE FUNCTION incident_dispatch() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE severity text;
    BEGIN
        IF NEW.muted_until > now() AND NEW.recovered_at IS NULL THEN RETURN NEW; END IF;
        severity = CASE WHEN NEW.recovered_at IS NOT NULL THEN 'P3'
                   WHEN NEW.occurrences >= coalesce(
                     (SELECT escalate FROM incident_rule WHERE task=NEW.task),3) THEN 'P1'
                   ELSE 'P2' END;
        IF NOT EXISTS (SELECT 1 FROM duty_receipt WHERE source=NEW.task
                      AND event_key=NEW.id::text AND level=severity) THEN
            PERFORM dispatch_duty(NEW.task,NEW.id::text,severity,
                CASE WHEN NEW.recovered_at IS NULL THEN '连续异常 '||NEW.occurrences||' 次'
                ELSE '任务已恢复' END);
        END IF;
        RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER incident_to_shift AFTER INSERT OR UPDATE ON operation_incident
                 FOR EACH ROW EXECUTE FUNCTION incident_dispatch()""")
    op.execute("""CREATE TABLE risk_rule(
        org uuid PRIMARY KEY REFERENCES customer_org(id), revision integer NOT NULL,
        warning int NOT NULL, urgent int NOT NULL, critical int NOT NULL,
        wallet_micros bigint CHECK(wallet_micros>0), burst int NOT NULL,
        days int NOT NULL, media text[] NOT NULL,
        CHECK(0<warning AND warning<urgent AND urgent<critical AND critical<100),
        CHECK(burst BETWEEN 1 AND 10000000 AND days BETWEEN 1 AND 90)
    )""")
    op.execute("""CREATE TABLE risk_state(
        org uuid REFERENCES customer_org(id), subject text, stage int NOT NULL,
        cycle text NOT NULL, checked_at timestamptz NOT NULL, PRIMARY KEY(org,subject)
    )""")
    op.execute("""CREATE TABLE risk_event(
        notification_id uuid PRIMARY KEY REFERENCES customer_notification(id),
        level text NOT NULL, subject text NOT NULL, token_id uuid REFERENCES api_token(id),
        observed_at timestamptz NOT NULL
    )""")
    op.execute("""ALTER TABLE sms_message
        ADD COLUMN notification_id uuid REFERENCES customer_notification(id)""")
    op.execute("""CREATE INDEX sms_notification ON sms_message(notification_id)
                  WHERE notification_id IS NOT NULL""")
    op.execute("""CREATE TABLE local_notification_receipt(
        notification_id uuid REFERENCES customer_notification(id),
        medium text, received_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(notification_id,medium)
    )""")
    op.execute("""CREATE FUNCTION dispatch_local_notice() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO local_notification_receipt(notification_id,medium)
        SELECT NEW.id, unnest(media) FROM risk_rule WHERE org=NEW.customer_org_id;
        RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER local_notice AFTER INSERT ON customer_notification
                  FOR EACH ROW EXECUTE FUNCTION dispatch_local_notice()""")
    op.execute("""CREATE TABLE supply_monitor(
        channel_id uuid PRIMARY KEY REFERENCES channel(id), revision int NOT NULL DEFAULT 0,
        automatic boolean NOT NULL DEFAULT false, verify_hold boolean NOT NULL DEFAULT false,
        fail_limit int NOT NULL DEFAULT 3 CHECK(fail_limit BETWEEN 1 AND 20),
        pass_limit int NOT NULL DEFAULT 2 CHECK(pass_limit BETWEEN 1 AND 20),
        notice_days int NOT NULL DEFAULT 7 CHECK(notice_days BETWEEN 1 AND 90),
        contract_end timestamptz, state text NOT NULL DEFAULT 'normal'
          CHECK(state IN ('normal','open','observing','held')),
        failures int NOT NULL DEFAULT 0, successes int NOT NULL DEFAULT 0,
        last_check timestamptz, last_result text, observed_since timestamptz,
        last_call bigint, last_probe bigint, guard_reason text
    )""")
    op.execute("""CREATE TABLE supply_order(
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        channel_id uuid NOT NULL REFERENCES channel(id), category text NOT NULL,
        severity text NOT NULL, summary text NOT NULL, evidence text NOT NULL,
        opened_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
        resolution text, resolved_by text, UNIQUE(channel_id,category,evidence)
    )""")
    op.execute("""CREATE INDEX supply_order_recent ON supply_order(channel_id,id DESC)""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM duty_shift)
        OR EXISTS(SELECT 1 FROM duty_receipt) OR EXISTS(SELECT 1 FROM risk_rule)
        OR EXISTS(SELECT 1 FROM risk_event) OR EXISTS(SELECT 1 FROM supply_monitor)
        OR EXISTS(SELECT 1 FROM sms_message WHERE notification_id IS NOT NULL)
        THEN RAISE EXCEPTION 'alert history prevents downgrade'; END IF; END $$""")
    op.execute("DROP TRIGGER incident_to_shift ON operation_incident")
    op.execute("DROP FUNCTION incident_dispatch()")
    op.execute("DROP FUNCTION dispatch_duty(text,text,text,text)")
    op.execute("DROP TRIGGER local_notice ON customer_notification")
    op.execute("DROP FUNCTION dispatch_local_notice()")
    op.execute("ALTER TABLE sms_message DROP COLUMN notification_id")
    op.execute("""DROP TABLE supply_order,supply_monitor,local_notification_receipt,
                  risk_event,risk_state,risk_rule,duty_receipt,duty_shift""")
