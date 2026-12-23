"""部门项目之下登记应用，令牌不得跨项目绑定。"""

from alembic import op

revision = "0066"
down_revision = "0065"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE project_application (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL REFERENCES project(id),
            name varchar(100) NOT NULL CHECK (btrim(name) <> ''),
            UNIQUE(project_id, name), UNIQUE(project_id, id)
        )
    """)
    op.execute("""
        ALTER TABLE api_token ADD COLUMN application_id uuid,
        ADD CONSTRAINT application_requires_project
          CHECK (application_id IS NULL OR project_id IS NOT NULL),
        ADD CONSTRAINT token_project_application FOREIGN KEY(project_id, application_id)
        REFERENCES project_application(project_id, id)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE api_token DROP COLUMN application_id")
    op.execute("DROP TABLE project_application")
