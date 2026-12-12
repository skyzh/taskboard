"""Install or adopt indexes for tags, worker runs and peer requests."""

from alembic import op

from taskboard_server.migrate import require_core_indexes
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0016_core_indexes"
down_revision = "0015_goal_evidence"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    db.execute("CREATE INDEX IF NOT EXISTS task_tags_by_tag ON task_tags (tag, task_id)")
    db.execute("CREATE INDEX IF NOT EXISTS worker_runs_task ON worker_runs (task_id, id)")
    db.execute("CREATE INDEX IF NOT EXISTS peer_asks_source ON peer_asks (source_task_id, task_id)")
    require_core_indexes(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
