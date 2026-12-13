"""Install or adopt attention wait links and their event index."""

from alembic import op

from taskboard_server.migrate import require_wait_links
from taskboard_server.migration_adapter import MigrationAdapter
from taskboard_server.migrations.wait_links import ATTENTION_WAIT_SCHEMA
from tasks_storage import postgres_ddl

revision = "0019_attention_wait_links"
down_revision = "0018_attention_indexes"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    postgres = connection.dialect.name == "postgresql"
    db.execute(postgres_ddl(ATTENTION_WAIT_SCHEMA) if postgres else ATTENTION_WAIT_SCHEMA)
    columns = db.catalog().get_columns("attention_wait_links")
    if not any(column["name"] == "started_event_id" for column in columns):
        statement = "ALTER TABLE attention_wait_links ADD COLUMN started_event_id INTEGER REFERENCES events (id)"
        db.execute(postgres_ddl(statement) if postgres else statement)
    db.execute("CREATE INDEX IF NOT EXISTS attention_wait_event ON attention_wait_links (event_id)")
    require_wait_links(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
