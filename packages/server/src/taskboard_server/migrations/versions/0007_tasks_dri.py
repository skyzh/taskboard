"""Version the index used to find tickets by owner."""

from alembic import op

from taskboard_server.migrate import require_tasks_dri_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0007_tasks_dri"
down_revision = "0006_events_task_current"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    # Earlier releases installed this index at startup. Adopt the exact definition in place.
    db.execute("CREATE INDEX IF NOT EXISTS tasks_dri ON tasks (dri, id)")
    require_tasks_dri_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
