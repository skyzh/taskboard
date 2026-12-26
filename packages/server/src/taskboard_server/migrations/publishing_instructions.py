"""Portable publishing instructions for service ledgers on both engines."""


INSTRUCTIONS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS personal_agent_instructions (
        owner TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        instructions TEXT NOT NULL
    )
"""


def install(connection):
    """The service migration has prepared board_principals on this connection."""
    connection.execute(INSTRUCTIONS_SCHEMA)
