"""Register release conditions against an existing ticket source."""

from alembic import op

from taskboard_server.migrate import require_release_watches

revision = "0020_release_watches"
down_revision = "0019_attention_wait_links"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    connection.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS github_release_watches (
            task_id BIGINT NOT NULL,
            source_id BIGINT NOT NULL,
            condition TEXT NOT NULL CHECK (condition IN ('eligible', 'deployed')),
            action TEXT NOT NULL CHECK (action IN ('notify', 'resume')),
            generation BIGINT NOT NULL REFERENCES events (id),
            last_event_id BIGINT REFERENCES events (id),
            contains_change BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (task_id, source_id, condition),
            FOREIGN KEY (task_id, source_id) REFERENCES task_sources (task_id, source_id) ON DELETE CASCADE
        )
    """)
    connection.exec_driver_sql("""CREATE INDEX IF NOT EXISTS release_watch_sources
                                  ON github_release_watches (condition, source_id, task_id)""")
    require_release_watches(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
