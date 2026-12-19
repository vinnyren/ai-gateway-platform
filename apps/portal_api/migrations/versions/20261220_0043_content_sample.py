"""部门正文采样率，未配置仍保留原有开关行为。"""

from alembic import op

revision = "0043"
down_revision = "0042"


def upgrade() -> None:
    op.execute("""ALTER TABLE department ADD COLUMN content_sample_percent integer
        NOT NULL DEFAULT 100 CHECK (content_sample_percent BETWEEN 1 AND 100)""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM department WHERE content_sample_percent <> 100)
        THEN RAISE EXCEPTION 'restore retention settings first'; END IF;
        ALTER TABLE department DROP COLUMN content_sample_percent;
        END $$""")
