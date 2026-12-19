"""由任务上报原子地创建、去重、恢复告警。"""

from alembic import op

revision = "0042"
down_revision = "0041"


def upgrade() -> None:
    op.execute("""CREATE TABLE incident_rule (
        task text PRIMARY KEY, escalate integer NOT NULL CHECK (escalate BETWEEN 1 AND 100)
    )""")
    op.execute("""CREATE TABLE operation_incident (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, task text NOT NULL,
        opened_at timestamptz NOT NULL, last_at timestamptz NOT NULL, recovered_at timestamptz,
        occurrences integer NOT NULL DEFAULT 1, run_id bigint NOT NULL,
        owner text, acknowledged_at timestamptz, muted_until timestamptz,
        version integer NOT NULL DEFAULT 1
    )""")
    op.execute(
        "CREATE UNIQUE INDEX incident_active ON operation_incident(task) WHERE recovered_at IS NULL"
    )
    op.execute("""CREATE FUNCTION observe_job_result() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.exit_code <> 0 OR coalesce(NEW.differences,0) <> 0 THEN
            INSERT INTO operation_incident(task,opened_at,last_at,run_id)
              VALUES(NEW.task,NEW.finished_at,NEW.finished_at,NEW.id)
              ON CONFLICT(task) WHERE recovered_at IS NULL DO UPDATE SET
                last_at=EXCLUDED.last_at,run_id=EXCLUDED.run_id,
                occurrences=operation_incident.occurrences+1,version=operation_incident.version+1;
          ELSE
            UPDATE operation_incident SET recovered_at=NEW.finished_at,version=version+1
              WHERE recovered_at IS NULL AND task=NEW.task;
          END IF;
          RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER incident_on_job AFTER INSERT ON maintenance_history
        FOR EACH ROW EXECUTE FUNCTION observe_job_result()""")
    op.execute("""INSERT INTO operation_incident(task,opened_at,last_at,run_id)
        SELECT task,finished_at,finished_at,id FROM
        (SELECT DISTINCT ON (task) * FROM maintenance_history ORDER BY task,id DESC) m
        WHERE exit_code<>0 OR coalesce(differences,0)<>0""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM operation_incident)
        OR EXISTS(SELECT 1 FROM incident_rule)
        THEN RAISE EXCEPTION 'incident history prevents downgrade'; END IF; END $$""")
    op.execute("DROP TRIGGER incident_on_job ON maintenance_history")
    op.execute("DROP FUNCTION observe_job_result()")
    op.execute("DROP TABLE operation_incident,incident_rule")
