"""运行中心的历史和重试请求，兼容只更新 maintenance_run 的旧 worker。"""

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE maintenance_history (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            LIKE maintenance_run INCLUDING DEFAULTS
        )""")
    op.execute("CREATE INDEX maintenance_history_recent ON maintenance_history(task, id DESC)")
    op.execute("""
        INSERT INTO maintenance_history
            (task, started_at, finished_at, exit_code, last_success_at,
                differences, difference_micros)
        SELECT task, started_at, finished_at, exit_code, last_success_at,
            differences, difference_micros
        FROM maintenance_run""")
    op.execute("""
        CREATE FUNCTION append_maintenance_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO maintenance_history
              (task, started_at, finished_at, exit_code, last_success_at,
                differences, difference_micros)
          VALUES (NEW.task, NEW.started_at, NEW.finished_at, NEW.exit_code,
              NEW.last_success_at, NEW.differences, NEW.difference_micros);
          DELETE FROM maintenance_history WHERE task=NEW.task AND id <= (
             SELECT id FROM maintenance_history WHERE task=NEW.task
             ORDER BY id DESC OFFSET 200 LIMIT 1
          );
          RETURN NEW;
        END $$""")
    op.execute("""
        CREATE TRIGGER maintenance_history_append AFTER INSERT OR UPDATE ON maintenance_run
        FOR EACH ROW EXECUTE FUNCTION append_maintenance_history()""")
    op.execute("""
        CREATE TABLE maintenance_retry (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            task text NOT NULL, run_id bigint NOT NULL UNIQUE,
            requested_at timestamptz NOT NULL DEFAULT now(),
            requested_by text NOT NULL, finished_at timestamptz,
            started_at timestamptz, exit_code integer,
            CONSTRAINT maintenance_retry_allowlist CHECK (
                task IN ('reconcile-ledger','reconcile-payments')
            )
        )""")
    op.execute(
        "CREATE UNIQUE INDEX one_live_retry ON maintenance_retry(task) WHERE finished_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE maintenance_retry")
    op.execute("DROP TRIGGER maintenance_history_append ON maintenance_run")
    op.execute("DROP FUNCTION append_maintenance_history()")
    op.execute("DROP TABLE maintenance_history")
