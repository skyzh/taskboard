"""Adopt requester-specific ask rechecks in the core migration transaction."""

from sqlalchemy import inspect


ASK_RECHECK_ACKNOWLEDGMENTS = """
    CREATE TABLE IF NOT EXISTS ask_recheck_acknowledgments (
        requester TEXT NOT NULL,
        cue_key TEXT NOT NULL,
        acknowledged_at TEXT NOT NULL,
        PRIMARY KEY (requester, cue_key)
    )
"""

ASK_RECHECK_DEFERRALS = """
    CREATE TABLE IF NOT EXISTS ask_recheck_deferrals (
        requester TEXT NOT NULL,
        cue_key TEXT NOT NULL,
        deferred_until TEXT NOT NULL,
        PRIMARY KEY (requester, cue_key)
    )
"""


ACKS = "ask_recheck_acknowledgments"
DEFERRALS = "ask_recheck_deferrals"
RECHECK_TABLES = {ACKS: ASK_RECHECK_ACKNOWLEDGMENTS, DEFERRALS: ASK_RECHECK_DEFERRALS}


def require_layout(tables, *, legacy):
    # Both features shipped during 0005, acknowledgments first (#451, then #989).
    if ACKS not in tables and (not legacy or DEFERRALS in tables):
        raise ValueError(f"Missing {ACKS}. Restore a verified backup before continuing.")
    if DEFERRALS not in tables and not legacy:
        raise ValueError(f"Missing {DEFERRALS}. Restore a verified backup before continuing.")


def expected_columns(table):
    return ["requester", "cue_key", "acknowledged_at" if table == ACKS else "deferred_until"]


def require_sqlite_rechecks(db, tables, *, legacy):
    require_layout(tables, legacy=legacy)
    for table in RECHECK_TABLES:
        if table not in tables:
            continue
        # Both shipped definitions use SQLite's default BINARY comparisons.
        # index_xinfo alone misses a NOCASE column overridden by a BINARY key.
        row = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)).fetchone()
        expected = RECHECK_TABLES[table].replace(" IF NOT EXISTS", "")
        if (not row or row[0].lower().split() != expected.lower().split()
                or any(r[2] and r[3] != "pk" for r in db.execute(f"PRAGMA index_list({table})"))):
            raise ValueError(f"Taskboard requires an intact {table} table.")


def check_rechecks(connection, *, install=False):
    catalog = inspect(connection)
    tables = {table for table in RECHECK_TABLES if catalog.has_table(table)}
    if connection.dialect.name == "sqlite":
        require_sqlite_rechecks(connection.connection.driver_connection, tables, legacy=install)
    else:
        require_layout(tables, legacy=install)
        for table in tables:
            columns = [(c["name"], str(c["type"]), c["nullable"]) for c in catalog.get_columns(table)]
            if (columns != [(name, "TEXT", False) for name in expected_columns(table)]
                    or catalog.get_pk_constraint(table)["constrained_columns"] != ["requester", "cue_key"]
                    or catalog.get_foreign_keys(table)
                    or any(index["unique"] for index in catalog.get_indexes(table))):
                raise ValueError(f"Taskboard requires an intact {table} table.")
    if install:
        for table, statement in RECHECK_TABLES.items():
            if table not in tables:
                connection.exec_driver_sql(statement)
