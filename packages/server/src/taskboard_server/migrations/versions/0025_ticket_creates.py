"""Keep ordinary create receipts with the tickets they identify."""

from alembic import op

revision = "0025_ticket_creates"
down_revision = "0024_request_tags"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS ticket_create_receipts (
            actor TEXT NOT NULL,
            key_digest TEXT NOT NULL,
            payload_digest TEXT NOT NULL,
            task_id BIGINT NOT NULL REFERENCES tasks(id),
            ticket_key TEXT NOT NULL,
            receipt TEXT NOT NULL,
            PRIMARY KEY (actor, key_digest)
        )
    """)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
