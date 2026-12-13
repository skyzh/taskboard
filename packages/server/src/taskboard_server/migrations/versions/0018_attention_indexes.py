"""Install or adopt attention requests and their lookup indexes."""

from alembic import op

from taskboard_server.migrate import require_attention_indexes
from taskboard_server.migration_adapter import MigrationAdapter
from taskboard_server.migrations.attention import ATTENTION_SCHEMA
from tasks_storage import postgres_ddl

revision = "0018_attention_indexes"
down_revision = "0017_tasknote_snapshots"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    postgres = connection.dialect.name == "postgresql"
    db.execute(postgres_ddl(ATTENTION_SCHEMA) if postgres else ATTENTION_SCHEMA)
    columns = {column["name"] for column in db.catalog().get_columns("attention_requests")}
    for name, declaration in (
        ("remind_on", "TEXT"),
        ("unblocks_task_id", "INTEGER REFERENCES tasks (id)"),
        ("request_key", "TEXT"),
        ("intent", "TEXT CHECK (intent IN ('ask', 'fyi'))"),
        ("canceled_at", "TEXT"),
        ("answer", "TEXT"),
        ("question", "TEXT"),
        ("resolved_by", "TEXT"),
    ):
        if name not in columns:
            statement = f"ALTER TABLE attention_requests ADD COLUMN {name} {declaration}"
            db.execute(postgres_ddl(statement) if postgres else statement)
    db.execute("CREATE INDEX IF NOT EXISTS attention_recipient ON attention_requests (recipient, id)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS attention_request_key ON attention_requests (task_id, sender, request_key)")
    require_attention_indexes(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
