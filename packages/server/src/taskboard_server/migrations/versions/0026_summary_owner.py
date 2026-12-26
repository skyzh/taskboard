"""Limit SQLite Summary owner searches to relevant event logs."""

from alembic import op

from taskboard_server.migrations import summary_owner

revision = "0026_summary_owner"
down_revision = "0025_ticket_creates"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS " + summary_owner.INDEX)
        summary_owner.require(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
