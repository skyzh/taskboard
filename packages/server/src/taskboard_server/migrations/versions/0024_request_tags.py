"""Keep custom tags with requests and each superseded FYI revision."""

from alembic import op
from sqlalchemy import inspect

from taskboard_server.migrate import require_request_tags

revision = "0024_request_tags"
down_revision = "0023_release_lookup"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    # A fresh ledger has not yet passed the historical FYI preparation step.
    connection.exec_driver_sql("""
    CREATE TABLE IF NOT EXISTS attention_fyi_revisions (
        request_id BIGINT NOT NULL REFERENCES attention_requests (id),
        revision BIGINT NOT NULL CHECK (revision >= 0),
        reason TEXT NOT NULL,
        links TEXT NOT NULL,
        superseded_at TEXT NOT NULL,
        PRIMARY KEY (request_id, revision)
    )
""")
    for table in ("attention_requests", "attention_fyi_revisions"):
        if not any(column["name"] == "tags" for column in inspect(connection).get_columns(table)):
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
    require_request_tags(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
