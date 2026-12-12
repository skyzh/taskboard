"""Install or adopt the unique historical Activity request index."""

from alembic import op

from taskboard_server.migrate import require_backfill_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0013_backfill_key"
down_revision = "0012_report_indexes"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    MigrationAdapter(connection).execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS events_backfill_key "
        "ON events (task_id, actor, backfill_key) WHERE backfill"
    )
    require_backfill_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
