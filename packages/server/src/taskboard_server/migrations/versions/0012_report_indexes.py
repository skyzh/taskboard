"""Install or adopt the existing Reports event indexes."""

from alembic import op

from taskboard_server.migrate import require_report_indexes
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0012_report_indexes"
down_revision = "0011_events_task"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    db.execute("CREATE INDEX IF NOT EXISTS events_presence_time ON events (at)")
    if connection.dialect.name == "sqlite":
        # The combined active report visits each owner's tasks before reading their outcomes.
        db.execute(
            "CREATE INDEX IF NOT EXISTS events_task_report_outcome ON events (task_id, id) "
            "WHERE action IN ('done', 'decide')"
        )
    require_report_indexes(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
