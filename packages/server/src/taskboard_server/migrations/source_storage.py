"""Adopt the source graph intact. Neither links nor receipts can be inferred."""

from pathlib import Path
import re
import sqlite3

from sqlalchemy import column, inspect, select, table

from tasks_storage import postgres_ddl
import watches


TABLES = {
    "sources": ("id", "kind", "source_key", "target", "digest"),
    "task_sources": ("task_id", "source_id"),
    "source_deliveries": ("source_id", "delivery_key"),
}
KEYS = {
    "sources": {"PRIMARY KEY (id)", "UNIQUE (kind, source_key)"},
    "task_sources": {"PRIMARY KEY (task_id, source_id)", "FOREIGN KEY (task_id) REFERENCES tasks(id)",
                     "FOREIGN KEY (source_id) REFERENCES sources(id)"},
    "source_deliveries": {"PRIMARY KEY (source_id, delivery_key)", "FOREIGN KEY (source_id) REFERENCES sources(id)"},
}


INTAKE_ERRORS = """
    CREATE TABLE IF NOT EXISTS intake_errors (
        source_id INTEGER NOT NULL REFERENCES sources (id),
        stage TEXT NOT NULL,
        error TEXT NOT NULL,
        at TEXT NOT NULL,
        PRIMARY KEY (source_id, stage)
    )
"""


def sqlite_valid(connection, table, ddl, fields):
    # Compare the installed definition, including collations, FK actions and
    # rowid allocation. SQLite quotes identifiers after a table rename.
    run = connection.exec_driver_sql
    definition = run("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name=?", (table,)).scalar()
    if not definition:
        return False
    for name in (*TABLES, "tasks", "intake_errors"):
        definition = definition.replace(f'"{name}"', name)
    if re.findall(r"\w+|[^\s]", definition.lower()) != re.findall(r"\w+|[^\s]", ddl.replace("IF NOT EXISTS ", "").lower()):
        return False
    if any(index[2] and index[3] == "c" for index in run(f"PRAGMA main.index_list({table})")):
        return False
    if run(f"PRAGMA main.foreign_key_check({table})").first():
        return False
    # Decode text before opening an import destination. SQLite accepts
    # malformed UTF-8 as TEXT and PostgreSQL cannot store embedded NULs.
    try:
        db = connection.connection.driver_connection
        for row in db.execute(f"SELECT * FROM main.{table}"):
            for field, value in zip(fields, row, strict=True):
                if field in ("id", "source_id", "task_id"):
                    if not isinstance(value, int):
                        return False
                elif field != "digest" or value is not None:
                    if not isinstance(value, str) or "\0" in value:
                        return False
    except (sqlite3.Error, UnicodeError):
        return False
    return True


def postgres_valid(connection, table, fields, constraints):
    run = connection.exec_driver_sql
    columns = run("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, attidentity,
               NOT atthasdef AND attcollation = t.typcollation
        FROM pg_attribute a JOIN pg_type t ON t.oid = atttypid
        WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped
        ORDER BY attnum
    """, (table,)).all()
    expected = [(name, "bigint" if name in ("id", "source_id", "task_id", "event_id") else "text",
                 name != "digest", "d" if name == "id" else "", True) for name in fields]
    if columns != expected:
        return False
    # Compare actual keys, not their names. A second unique arbiter can
    # suppress an unrelated INSERT ... ON CONFLICT DO NOTHING.
    keys = run("""
        SELECT pg_get_constraintdef(oid), convalidated AND NOT condeferrable
        FROM pg_constraint WHERE conrelid = to_regclass(%s) AND contype IN ('p','u','f','x')
    """, (table,)).all()
    if len(keys) != len(constraints) or {key for key, valid in keys if valid} != constraints:
        return False
    indexes = run("""
        SELECT indisvalid AND indisready AND indimmediate FROM pg_index
        WHERE indrelid = to_regclass(%s) AND indisunique
    """, (table,)).all()
    return len(indexes) == (2 if table == "sources" else 1) and all(row[0] for row in indexes)


def require_source_identity(connection):
    """Read the owned identity without consuming a value or guessing a repair."""
    invalid = "Unsafe sources.id sequence. Stop for operator review before allocating source IDs."
    maximum = connection.exec_driver_sql("SELECT max(id) FROM sources").scalar()
    # Cached allocations can still be outstanding in another session.
    # Only the installed noncycling, unit-step generator has a known next ID.
    generator = connection.exec_driver_sql("""
        SELECT n.nspname, c.relname, s.seqmax
        FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_depend d ON d.classid = 'pg_class'::regclass AND d.objid = c.oid
        JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
        WHERE d.refclassid = 'pg_class'::regclass AND d.refobjid = 'sources'::regclass
          AND a.attname = 'id' AND d.deptype = 'i'
          AND s.seqincrement = 1 AND s.seqcache = 1 AND NOT s.seqcycle
    """).one_or_none()
    if generator is None:
        raise ValueError(invalid)
    schema, name, limit = generator
    sequence = table(name, column("last_value"), column("is_called"), schema=schema)
    last, called = connection.execute(select(sequence)).one()
    candidate = last + 1 if called else last
    if candidate > limit or (maximum is not None and candidate <= maximum):
        raise ValueError(invalid)


def require(connection, *, fresh=False):
    catalog = inspect(connection)
    tables = set(catalog.get_table_names())
    sqlite = connection.dialect.name == "sqlite"
    for table, ddl in zip(TABLES, watches.SCHEMA, strict=True):
        invalid = f"Invalid {table}. Stop for operator review. Preserve source identities, links and deliveries."
        if sqlite:
            if connection.exec_driver_sql(
                "SELECT 1 FROM temp.sqlite_schema WHERE name = ? COLLATE NOCASE", (table,)
            ).first():
                raise ValueError(invalid)
        elif connection.exec_driver_sql("""
            SELECT 1 FROM pg_class WHERE oid = to_regclass(%s)
            AND (relnamespace <> current_schema()::regnamespace OR relkind <> 'r' OR relpersistence <> 'p')
        """, (table,)).first():
            raise ValueError(invalid)
        if fresh:
            if table in tables or catalog.has_table(table):
                raise ValueError(invalid)
            continue
        if table not in tables:
            raise ValueError(f"Missing {table}. Restore a verified backup before startup, upgrade or import.")
        if not (sqlite_valid(connection, table, ddl, TABLES[table]) if sqlite
                else postgres_valid(connection, table, TABLES[table], KEYS[table])):
            raise ValueError(invalid)
    if fresh:
        return
    for kind, target in connection.exec_driver_sql("SELECT kind, target FROM sources"):
        if kind == "tasknote":
            if not Path(target).is_absolute():
                raise ValueError("Invalid sources. Stop for operator review of historical file links.")
        elif kind not in watches.PROVIDERS:
            raise ValueError("Invalid sources. Stop for operator review of unknown provider kinds.")
    if not sqlite:
        require_source_identity(connection)
        for child, column, parent in (("task_sources", "task_id", "tasks"),
                                      ("task_sources", "source_id", "sources"),
                                      ("source_deliveries", "source_id", "sources")):
            if connection.exec_driver_sql(
                f"SELECT 1 FROM {child} c LEFT JOIN {parent} p ON p.id=c.{column} WHERE p.id IS NULL LIMIT 1"
            ).first():
                raise ValueError(f"Invalid {child}. Stop for operator review of missing parents.")


def install(connection):
    # PostgreSQL intake and extension tables need sources during prepare.
    from tasks_core import CREATE_TASKS

    for ddl in (CREATE_TASKS, *watches.SCHEMA):
        connection.exec_driver_sql(postgres_ddl(ddl) if connection.dialect.name == "postgresql" else ddl)


def missing_intake(connection, *, seed=False):
    """Only service preparation can introduce this table on a new or standalone ledger."""
    name = "intake_errors"
    fields = ("source_id", "stage", "error", "at")
    constraints = {"PRIMARY KEY (source_id, stage)", "FOREIGN KEY (source_id) REFERENCES sources(id)"}
    invalid = "Invalid intake_errors. Stop for operator review. Preserve unresolved failures."
    run = connection.exec_driver_sql
    sqlite = connection.dialect.name == "sqlite"
    if sqlite:
        if run("SELECT 1 FROM temp.sqlite_schema WHERE name='intake_errors' COLLATE NOCASE").first():
            raise ValueError(invalid)
        kind = run("SELECT type FROM main.sqlite_schema WHERE name='intake_errors' COLLATE NOCASE").scalar()
        if kind is not None and kind != "table":
            raise ValueError(invalid)
    else:
        kind = run("""
            SELECT relnamespace = current_schema()::regnamespace AND relkind = 'r' AND relpersistence = 'p'
            FROM pg_class WHERE oid = to_regclass('intake_errors')
        """).scalar()
        if kind is False:
            raise ValueError(invalid)
    if kind is None:
        # An unstamped CLI layout can still carry service release history.
        # Check the durable ledger both before WAL and under the writer lock.
        if seed and sqlite and run("""
            SELECT 1 FROM main.sqlite_schema
            WHERE type='table' AND name='github_release_watches' COLLATE NOCASE
        """).first():
            seed = run("SELECT 1 FROM main.github_release_watches LIMIT 1").first() is None
        if seed:
            return True
        raise ValueError("Missing intake_errors. Restore a verified backup before startup, upgrade or import.")
    if sqlite:
        valid = sqlite_valid(connection, name, INTAKE_ERRORS, fields)
    else:
        valid = postgres_valid(connection, name, fields, constraints) and not run("""
            SELECT 1 FROM intake_errors e LEFT JOIN sources s ON s.id=e.source_id WHERE s.id IS NULL LIMIT 1
        """).first()
    if not valid:
        raise ValueError(invalid)
    return False


def install_intake(connection):
    ddl = INTAKE_ERRORS.replace("IF NOT EXISTS ", "")
    connection.exec_driver_sql(postgres_ddl(ddl) if connection.dialect.name == "postgresql" else ddl)
    missing_intake(connection)
