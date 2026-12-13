"""Install or adopt saved ticket note digests."""

from alembic import op

from taskboard_server.migrate import require_tasknote_snapshots
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0017_tasknote_snapshots"
down_revision = "0016_core_indexes"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    id_type = "BIGINT" if connection.dialect.name == "postgresql" else "INTEGER"
    MigrationAdapter(connection).execute(f"""
        CREATE TABLE IF NOT EXISTS tasknote_snapshots (
            task_id {id_type} PRIMARY KEY REFERENCES tasks (id),
            digest TEXT NOT NULL
        )
    """)
    require_tasknote_snapshots(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
