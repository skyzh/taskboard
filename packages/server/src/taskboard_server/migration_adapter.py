"""Database operations for revisions using Alembic's active connection."""

from sqlalchemy import inspect, text


class MigrationAdapter:
    """Run migration operations without changing connection or transaction ownership."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, parameters=None):
        """Execute SQL with named bind parameters and return its SQLAlchemy result."""
        return self.connection.execute(text(statement), parameters)

    def catalog(self):
        """Read the current schema, including DDL executed earlier in this revision."""
        return inspect(self.connection)

    def insert_id(self, statement, id_column):
        """Execute a one-row SQLAlchemy insert and return its generated ID."""
        return self.connection.execute(statement.returning(id_column)).scalar_one()
