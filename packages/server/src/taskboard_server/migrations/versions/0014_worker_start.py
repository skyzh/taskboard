"""Install or adopt the worker start receipt index."""

from alembic import op

from taskboard_server.migrate import require_worker_start_index
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0014_worker_start"
down_revision = "0013_backfill_key"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    action = (
        "json_extract(context, '$.audit.action')" if connection.dialect.name == "sqlite"
        else "(CAST(context AS jsonb) #>> '{audit,action}')"
    )
    MigrationAdapter(connection).execute(
        "CREATE INDEX IF NOT EXISTS events_task_worker_start ON events (task_id, id) WHERE "
        f"CASE WHEN action = 'log' THEN {action} = 'worker-start' ELSE FALSE END"
    )
    require_worker_start_index(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
