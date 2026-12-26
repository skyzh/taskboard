"""Install empty Personal Agent stores for a new fixed-server PostgreSQL import."""

from sqlalchemy import Text, inspect

from taskboard_server import personal_agents


CONNECTIONS = "personal_agent_connections"
APPROVALS = "personal_agent_cli_approvals"
FIELDS = {
    CONNECTIONS: ["id", "token_hash", "owner", "browser_session", "label", "expires_at"],
    APPROVALS: ["challenge", "owner", "browser_session", "expires_at"],
}
INVALID = "Missing or incompatible Personal Agent stores. Select an empty PostgreSQL import target."
OCCUPIED = "Import requires empty Personal Agent stores."


def require_table(catalog, table, fields):
    columns = catalog.get_columns(table)
    pk = catalog.get_pk_constraint(table)
    foreign = catalog.get_foreign_keys(table)
    unique = catalog.get_unique_constraints(table)
    keys = [["token_hash"]] if table == CONNECTIONS else []
    if ([c["name"] for c in columns] != fields
            or any(not isinstance(c["type"], Text) or c.get("computed") or c.get("default") is not None
                   or c["nullable"]
                   for c in columns)
            or catalog.get_check_constraints(table)
            or pk["constrained_columns"] != fields[:1]
            or [u["column_names"] for u in unique] != keys
            or any(idx["unique"] and not idx.get("duplicates_constraint") for idx in catalog.get_indexes(table))
            or len(foreign) != 1 or foreign[0]["constrained_columns"] != ["owner"]
            or foreign[0]["referred_table"] != "board_principals"
            or foreign[0]["referred_schema"] is not None
            or foreign[0]["referred_columns"] != ["ledger_key"] or foreign[0]["options"]):
        raise ValueError(INVALID)


def require_empty(connection):
    catalog = inspect(connection)
    if not set(catalog.get_table_names()).issuperset(FIELDS):
        raise ValueError(INVALID)
    for table, fields in FIELDS.items():
        require_table(catalog, table, fields)
        if connection.exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").first():
            raise ValueError(OCCUPIED)


def prepare(connection):
    """Use the existing migration transaction. Never clear or copy private rows."""
    catalog = inspect(connection)
    if not set(catalog.get_table_names()).intersection(FIELDS):
        if set(catalog.get_view_names() + catalog.get_materialized_view_names()).intersection(FIELDS):
            raise ValueError(INVALID)
        connection.exec_driver_sql(personal_agents.SCHEMA)
        connection.exec_driver_sql(personal_agents.CLI_SCHEMA)
    require_empty(connection)
