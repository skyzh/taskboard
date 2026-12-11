"""Version the partial index used to find a ticket's current state."""

from alembic import op

from taskboard_server.migrate import require_current_events_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0006_events_task_current"
down_revision = "0005_watched_fyi"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    # Earlier releases installed this index at startup. Adopt the exact definition in place.
    db.execute(
        "CREATE INDEX IF NOT EXISTS events_task_current ON events (task_id, id) "
        "WHERE action NOT IN ('source-event', 'log')"
    )
    require_current_events_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
