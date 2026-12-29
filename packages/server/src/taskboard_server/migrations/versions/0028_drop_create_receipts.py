"""Retire server-side ticket creation receipts without changing tickets."""

from alembic import op

from taskboard_server.migrations import ticket_receipts

revision = "0028_drop_create_receipts"
down_revision = "0027_requester_reviews"
branch_labels = None
depends_on = None


def upgrade():
    ticket_receipts.require(op.get_bind())
    op.drop_table(ticket_receipts.TABLE)


def downgrade():
    raise RuntimeError("Creation receipts cannot be reconstructed.")
