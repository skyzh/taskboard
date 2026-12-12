"""Narrow human review candidates by recipient before checking current state."""

from alembic import op

from taskboard_server.migrate import require_review_recipient_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0010_review_recipient"
down_revision = "0009_events_action"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    MigrationAdapter(connection).execute(
        "CREATE INDEX IF NOT EXISTS events_review_recipient ON events (waiting_on, task_id) WHERE state = 'human_review'"
    )
    require_review_recipient_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
