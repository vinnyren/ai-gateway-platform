"""审批节点写入申请快照。"""

from alembic import op

revision = "0055"
down_revision = "0054"


def upgrade() -> None:
    op.execute("""ALTER TABLE approval
        ADD COLUMN reviewers int NOT NULL DEFAULT 1 CHECK(reviewers IN (1,2)),
        ADD COLUMN review_hours int NOT NULL DEFAULT 48,
        ADD COLUMN first_checker varchar(255),ADD COLUMN first_note text,
        ADD CONSTRAINT distinct_approvers CHECK(first_checker IS NULL OR
            (reviewers=2 AND first_checker<>maker AND first_checker IS DISTINCT FROM checker))""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM approval WHERE reviewers=2 AND status='pending') THEN
    RAISE EXCEPTION 'resolve pending dual reviews first'; END IF; END $$""")
    op.execute("""ALTER TABLE approval DROP CONSTRAINT distinct_approvers,
        DROP COLUMN first_checker,DROP COLUMN first_note,
        DROP COLUMN review_hours,DROP COLUMN reviewers""")
