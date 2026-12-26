"""Additional project owners. The primary owner remains in projects.dri."""


SCHEMA = """
    CREATE TABLE IF NOT EXISTS project_owner_grants (
        project TEXT NOT NULL REFERENCES projects (prefix),
        principal TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    )
"""


def require_history(tables):
    if "project_owner_grants" not in tables:
        raise ValueError("Missing project_owner_grants. Verify owner history before preparing this ledger.")


def install(connection):
    connection.execute(SCHEMA)
