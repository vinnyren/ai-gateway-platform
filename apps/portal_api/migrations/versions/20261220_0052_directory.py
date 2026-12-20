"""员工目录游标。"""

from alembic import op

revision = "0052"
down_revision = "0051"


def upgrade() -> None:
    op.execute("""ALTER TABLE employee ADD COLUMN directory_source varchar(16),
                  ADD COLUMN directory_version bigint NOT NULL DEFAULT 0""")


def downgrade() -> None:
    op.execute("ALTER TABLE employee DROP COLUMN directory_source, DROP COLUMN directory_version")
