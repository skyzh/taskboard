"""Give pending Questions and Decisions an independent requester deadline."""

from alembic import op

from taskboard_server.migrations import requester_reviews

revision = "0027_requester_reviews"
down_revision = "0026_summary_owner"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    connection.exec_driver_sql(requester_reviews.CREATE)
    requester_reviews.require(connection)
    requester_reviews.backfill(connection.connection.driver_connection, postgres=connection.dialect.name == "postgresql")


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
