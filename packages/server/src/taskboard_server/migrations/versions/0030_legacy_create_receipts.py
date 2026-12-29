"""Keep ordinary create receipts with the tickets they identify."""

from alembic import op

from taskboard_server.migrations import ticket_receipts

revision = "0030_legacy_create_receipts"
down_revision = "0029_secondary_stores"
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
    ticket_receipts.require(op.get_bind())


def downgrade():
    raise RuntimeError("Keep legacy receipts until all supported callers have migrated.")
