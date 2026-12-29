"""Install worker state without opening any private files."""

from alembic import op
from sqlalchemy import inspect

from taskboard_server.migrations import secondary_stores

revision = "0029_secondary_stores"
down_revision = "0028_drop_create_receipts"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    existing = set(inspect(connection).get_table_names()).intersection(secondary_stores.TABLES)
    if not existing:
        for statement in secondary_stores.SCHEMA:
            connection.exec_driver_sql(statement)
    elif existing != set(secondary_stores.TABLES):
        raise ValueError("Incomplete secondary worker schema.")
    secondary_stores.require(connection)


def downgrade():
    raise RuntimeError("Worker claims and delivery receipts must survive restart.")
