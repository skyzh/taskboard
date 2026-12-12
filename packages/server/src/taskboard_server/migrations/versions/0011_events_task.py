"""Version the index used to find events by ticket."""

from alembic import op

from taskboard_server.migrate import require_events_task_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0011_events_task"
down_revision = "0010_review_recipient"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    # Earlier releases installed this index at startup. Adopt the exact definition in place.
    db.execute("CREATE INDEX IF NOT EXISTS events_task ON events (task_id, id)")
    require_events_task_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
