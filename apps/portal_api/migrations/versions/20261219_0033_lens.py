"""Lens 只留信号与证据索引、合成样例、模型配置和不可变评测记录。"""

from alembic import op

revision = "0033"
down_revision = "0032"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE lens_signal (
            id BIGSERIAL PRIMARY KEY,
            trace_id VARCHAR(32) NOT NULL,
            span_id VARCHAR(16) NOT NULL,
            category VARCHAR(24) NOT NULL CHECK (category IN
                ('error','slow','loop','quality','safety')),
            model TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE(trace_id, span_id, category, model)
        )
    """)
    op.execute("""
        CREATE TABLE lens_schedule (
            id BIGSERIAL PRIMARY KEY,
            hours INT NOT NULL CHECK (hours BETWEEN 1 AND 336),
            slow_ms INT NOT NULL CHECK (slow_ms > 0),
            model TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT true,
            next_run TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_failure TIMESTAMPTZ,
            UNIQUE(hours,slow_ms,model)
        )
    """)
    op.execute("""
        CREATE TABLE lens_investigation (
            id BIGSERIAL PRIMARY KEY,
            schedule_id BIGINT REFERENCES lens_schedule(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            slow_ms INT NOT NULL,
            hours INT NOT NULL,
            model TEXT NOT NULL,
            reviewer TEXT,
            reviewed INT NOT NULL,
            truncated BOOLEAN NOT NULL,
            findings JSONB NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE lens_prompt (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            version INT NOT NULL,
            model TEXT NOT NULL,
            temperature REAL NOT NULL,
            template TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE(name, version)
        )
    """)
    op.execute("""
        CREATE TABLE lens_release (
            id BIGSERIAL PRIMARY KEY,
            prompt_id BIGINT NOT NULL REFERENCES lens_prompt(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE lens_case (
            id BIGSERIAL PRIMARY KEY,
            dataset TEXT NOT NULL,
            trace_id VARCHAR(32),
            sample TEXT NOT NULL,
            expected TEXT NOT NULL,
            UNIQUE(dataset, sample)
        )
    """)
    op.execute("""
        CREATE TABLE lens_eval (
            id BIGSERIAL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            dataset TEXT NOT NULL,
            baseline_id BIGINT NOT NULL REFERENCES lens_prompt(id),
            candidate_id BIGINT NOT NULL REFERENCES lens_prompt(id),
            mode TEXT NOT NULL,
            report JSONB NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE lens_quota (
            day DATE PRIMARY KEY,
            calls INT NOT NULL CHECK (calls > 0)
        )
    """)
    op.execute("CREATE INDEX lens_release_prompt ON lens_release (prompt_id, id DESC)")
    op.execute("CREATE INDEX lens_eval_candidate ON lens_eval (candidate_id, id DESC)")
    for table in ("prompt", "release", "eval", "case", "investigation", "signal"):
        op.execute(f"""
            CREATE TRIGGER lens_{table}_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON lens_{table}
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """)


def downgrade() -> None:
    for table in (
        "quota",
        "eval",
        "case",
        "release",
        "prompt",
        "investigation",
        "schedule",
        "signal",
    ):
        op.drop_table(f"lens_{table}")
