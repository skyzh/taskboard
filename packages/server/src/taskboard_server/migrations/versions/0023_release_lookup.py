"""Install or validate the release history lookup for a task."""

from alembic import op

from taskboard_server.migrate import require_release_lookup

revision = "0023_release_lookup"
down_revision = "0022_wake_audit"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS release_tasks_by_task ON release_tasks (task_id, batch_id)"
    )
    require_release_lookup(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
