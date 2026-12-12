"""Version the index used to find events by action."""

from alembic import op

from taskboard_server.migrate import require_events_action_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0009_events_action"
down_revision = "0008_relationship_kinds"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    # Earlier releases installed this index at startup. Adopt the exact definition in place.
    db.execute("CREATE INDEX IF NOT EXISTS events_action ON events (action, id)")
    require_events_action_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
