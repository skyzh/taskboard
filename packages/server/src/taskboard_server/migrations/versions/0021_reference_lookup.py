"""Install the reverse reference lookup or adopt equivalent coverage."""

from alembic import op

from taskboard_server.migrate import check_reference_uniqueness, has_reference_lookup, require_reference_lookup

revision = "0021_reference_lookup"
down_revision = "0020_release_watches"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    check_reference_uniqueness(connection)
    if not has_reference_lookup(connection):
        connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS task_references_url ON task_references (url, task_id)")
        require_reference_lookup(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
