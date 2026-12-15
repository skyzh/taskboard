"""Index audit history for the sender's delivery and recovery checks."""

from alembic import op

from taskboard_server.migrate import require_wake_audit
from tasks_audit import SCHEMA
from tasks_storage import postgres_ddl

revision = "0022_wake_audit"
down_revision = "0021_reference_lookup"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    # Earlier SQLite boards created audit_events on the first audited action.
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS audit_events_wake ON audit_events (operation, actor, id, record_type)"
    )
    require_wake_audit(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
