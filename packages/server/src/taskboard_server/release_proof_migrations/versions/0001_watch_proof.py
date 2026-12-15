"""Add empty, independently versioned release proof storage."""

from alembic import op

revision = "0001_watch_proof"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE github_release_proofs (
            project TEXT NOT NULL REFERENCES projects(prefix),
            source_id BIGINT NOT NULL,
            task_id BIGINT NOT NULL,
            condition TEXT NOT NULL,
            generation BIGINT NOT NULL REFERENCES events(id),
            target TEXT NOT NULL,
            base_ref TEXT NOT NULL CHECK (base_ref = 'main'),
            merge_commit TEXT NOT NULL,
            merged_at TEXT NOT NULL,
            accepted_at TEXT NOT NULL,
            PRIMARY KEY (project, source_id, generation, merge_commit, merged_at),
            FOREIGN KEY (task_id, source_id, condition)
                REFERENCES github_release_watches(task_id, source_id, condition) ON DELETE CASCADE
        )
    """)


def downgrade():
    raise RuntimeError("Roll back the reader and retain the extension table.")
