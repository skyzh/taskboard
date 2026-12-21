"""Adopt the personal (watcher, owner) pairs without inferring them from ticket watches."""

import logging

from taskboard_server.migrations.checklist import tokens


COLUMNS = """(
        watcher TEXT NOT NULL,
        owner TEXT NOT NULL,
        PRIMARY KEY (watcher, owner)
    )"""
TABLE = "CREATE TABLE assignee_watches " + COLUMNS
LOCAL_TABLE = "CREATE TABLE IF NOT EXISTS assignee_watches " + COLUMNS
INVALID = "Invalid assignee_watches. Verify the watcher and owner pair before upgrading."
MISSING = "Missing assignee_watches. Run a schema upgrade."
REVIEW = ("Missing assignee_watches on an existing ledger. Review possible subscription loss. "
          "No person watches can be inferred from ticket watches.")


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'assignee_watches'
        UNION ALL SELECT type, sql FROM temp.sqlite_schema WHERE lower(name) = 'assignee_watches'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(TABLE):
        raise ValueError(INVALID)
    unique = [row[3] for row in connection.exec_driver_sql("PRAGMA main.index_list(assignee_watches)") if row[2]]
    if unique != ["pk"]:
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    row = connection.exec_driver_sql("""
        SELECT c.relkind, c.relpersistence,
               c.relnamespace = current_schema()::regnamespace AND c.oid = to_regclass('assignee_watches'),
               ARRAY(SELECT a.attname::text FROM pg_attribute a
                     WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                     ORDER BY a.attnum),
               NOT EXISTS (SELECT FROM pg_attribute a WHERE a.attrelid = c.oid
                   AND a.attnum > 0 AND NOT a.attisdropped AND
                   (a.atttypid <> 'text'::regtype OR NOT a.attnotnull OR a.atthasdef
                    OR a.attidentity <> '' OR a.attgenerated <> ''
                    OR a.attcollation <> (SELECT typcollation FROM pg_type WHERE oid = 'text'::regtype))),
               ARRAY(SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k
                     WHERE k.conrelid = c.oid AND k.contype <> 'n'),
               NOT EXISTS (SELECT FROM pg_index i WHERE i.indrelid = c.oid AND
                           (NOT i.indisvalid OR (i.indisunique AND NOT i.indisprimary)))
        FROM pg_class c WHERE c.relname = 'assignee_watches'
          AND (c.relnamespace = current_schema()::regnamespace OR c.oid = to_regclass('assignee_watches'))
    """).first()
    if row is None:
        return False
    if tuple(row) != ("r", "p", True, ["watcher", "owner"], True, ["PRIMARY KEY (watcher, owner)"], True):
        raise ValueError(INVALID)
    return True


def present(connection):
    return sqlite_present(connection) if connection.dialect.name == "sqlite" else postgres_present(connection)


def warn_missing():
    logging.getLogger(__name__).warning(REVIEW)
