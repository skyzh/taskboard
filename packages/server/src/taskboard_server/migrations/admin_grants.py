"""Persistent project creation grants on service ledgers."""


SCHEMA = """
    CREATE TABLE IF NOT EXISTS project_admin_grants (
        principal TEXT PRIMARY KEY REFERENCES board_principals (ledger_key)
    )
"""


def install(connection):
    """Service preparation has already installed board_principals."""
    connection.execute(SCHEMA)
