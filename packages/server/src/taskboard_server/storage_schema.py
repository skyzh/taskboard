"""Dialect-specific schema checks and compatibility triggers for existing Taskboard ledgers."""

from hashlib import sha256
import json
import sqlite3

import tasks_storage


SQLITE_ALIAS_RESERVATION = """
    CREATE TRIGGER IF NOT EXISTS reserve_task_project_alias
    AFTER INSERT ON tasks
    WHEN EXISTS (
        SELECT 1 FROM task_project_aliases
        WHERE project_prefix = NEW.project_prefix AND project_number = NEW.project_number
    )
    BEGIN
        UPDATE tasks SET project_number = (
            SELECT MAX(project_number) + 1 FROM task_project_aliases
            WHERE project_prefix = NEW.project_prefix
        ) WHERE id = NEW.id;
    END
"""

POSTGRES_ALIAS_RESERVATION = """
    CREATE OR REPLACE FUNCTION reserve_task_project_alias() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM task_project_aliases
            WHERE project_prefix = NEW.project_prefix AND project_number = NEW.project_number
        ) THEN
            NEW.project_number := (
                SELECT MAX(project_number) + 1 FROM task_project_aliases
                WHERE project_prefix = NEW.project_prefix
            );
        END IF;
        RETURN NEW;
    END;
    $$
"""


def reserve_aliases(db):
    # A predecessor server computes the next number using the current tasks alone.
    if isinstance(db, tasks_storage.Postgres):
        db.execute(POSTGRES_ALIAS_RESERVATION)
        db.execute(
            """CREATE OR REPLACE TRIGGER reserve_task_project_alias BEFORE INSERT ON tasks
               FOR EACH ROW EXECUTE FUNCTION reserve_task_project_alias()"""
        )
    else:
        db.execute(SQLITE_ALIAS_RESERVATION)


def guard_insert(db, table, name, blocked, message):
    if isinstance(db, tasks_storage.Postgres):
        db.execute(f"""
            CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {blocked} THEN
                    RAISE EXCEPTION '{message}' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$
        """)
        db.execute(f"""
            CREATE OR REPLACE TRIGGER {name} BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION {name}()
        """)
    else:
        db.execute(f"""
            CREATE TRIGGER IF NOT EXISTS {name} BEFORE INSERT ON {table}
            WHEN {blocked}
            BEGIN
                SELECT RAISE(ABORT, '{message}');
            END
        """)


def wake_member_layout(db, expected, *, locked, need):
    """Inspect the selected member table and return its layout and change marker."""
    sqlite = isinstance(db, sqlite3.Connection)
    if sqlite:
        need(expected == 'main')
        need([tuple(r) for r in db.execute(
            "SELECT schema,type FROM pragma_table_list WHERE name='inbox_wake_members' COLLATE NOCASE"
        )] == [('main', 'table')])
        cols = [tuple(r) for r in db.execute(
            """SELECT name,lower(type),"notnull",pk,hidden FROM pragma_table_xinfo('inbox_wake_members', 'main')"""
        )]
        links = {tuple(r) for r in db.execute(
            """SELECT "from","table","to" FROM pragma_foreign_key_list('inbox_wake_members', 'main')"""
        )}
    else:
        rel = db.execute("""
            SELECT n.nspname,t.oid FROM pg_catalog.pg_class t
            JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
            WHERE t.oid=to_regclass('inbox_wake_members') AND t.relkind='r'
              AND t.relpersistence='p' AND n.nspname=current_schema()
              AND NOT t.relispartition
        """).fetchone()
        need(rel and rel[0] == expected)
        if locked:
            db.execute('LOCK TABLE inbox_wake_members IN ACCESS SHARE MODE')
            need(db.execute("SELECT to_regclass('inbox_wake_members')::oid").fetchone()[0] == rel[1])
        cols = [tuple(r) for r in db.execute("""
            SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
                   EXISTS(SELECT FROM pg_constraint k WHERE k.conrelid=a.attrelid
                          AND k.contype='p' AND k.conkey=ARRAY[a.attnum]),
                   a.attgenerated::text<>'' OR a.attidentity::text<>''
            FROM pg_attribute a WHERE a.attrelid=%s AND a.attnum>0 AND NOT a.attisdropped
        """, (rel[1],))]
        links = {tuple(r) for r in db.execute("""
            SELECT a.attname,t.relname,b.attname FROM pg_constraint k
            JOIN pg_class t ON t.oid=k.confrelid
            JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=k.conkey[1]
            JOIN pg_attribute b ON b.attrelid=k.confrelid AND b.attnum=k.confkey[1]
            WHERE k.conrelid=%s AND k.contype='f' AND k.convalidated
              AND cardinality(k.conkey)=1 AND t.relnamespace=current_schema()::regnamespace
        """, (rel[1],))}
    identity = db.execute("PRAGMA main.schema_version").fetchone()[0] if sqlite else rel[1]
    return sqlite, cols, links, identity


def notification_layout(connection, schema, *, phase, require):
    """Verify the notification table and return its catalog change marker."""
    db = connection.connection.driver_connection
    if connection.dialect.name == "sqlite":
        _sqlite_notification_layout(db, require)
        return db.execute("PRAGMA main.schema_version").fetchone()[0]
    if phase in ("before", "locked"):
        require(db.execute("SHOW transaction_isolation").fetchone()[0] == "read committed",
                "writer needs read committed")
    return _postgres_notification_layout(db, schema, phase, require)


def _notification_columns(db, relation, expected, require):
    fields = db.execute("""
        SELECT attname, format_type(atttypid,atttypmod), attnotnull,
               attgenerated::text, attidentity::text, atthasdef
        FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped
        ORDER BY attnum
    """, (relation,)).fetchall()
    require(fields == [(*field, '', '', False) for field in expected])


def _sqlite_notification_layout(db, require):
    from tasks_extensions import SCHEMA
    from taskboard_server.migrations.checklist import tokens

    tables = db.execute("""
        SELECT schema, type FROM pragma_table_list WHERE name='extension_notifications' COLLATE NOCASE
    """)
    require([tuple(row) for row in tables] == [("main", "table")], "missing or unsupported table")
    row = db.execute("""
        SELECT sql FROM main.sqlite_schema
        WHERE type='table' AND name='extension_notifications'
    """).fetchone()
    ddl = next(s for s in SCHEMA if 'CREATE TABLE IF NOT EXISTS extension_notifications (' in s)
    require(row and tokens(row[0]) == tokens(ddl.replace(' IF NOT EXISTS', '')))


def _postgres_notification_layout(db, schema, phase, require):
    from psycopg import errors, sql

    require(db.execute("SELECT current_schema()").fetchone()[0] == schema, "wrong schema")
    if phase == "locked":
        try:
            db.execute(sql.SQL("LOCK TABLE {}.extension_notifications IN ACCESS SHARE MODE").format(
                sql.Identifier(schema)
            ))
        except errors.UndefinedTable:
            missing = True
        else:
            missing = False
        require(not missing, "missing table")
    row = db.execute("""
        SELECT oid FROM pg_class WHERE oid=to_regclass('extension_notifications')
          AND relnamespace=(SELECT oid FROM pg_namespace WHERE nspname=current_schema()) AND relkind='r'
          AND relpersistence='p' AND NOT relispartition AND NOT relrowsecurity
    """).fetchone()
    require(row, "missing or unsupported table")
    oid = row[0]
    _notification_columns(db, oid, [('event_id', 'bigint', True), ('recipient', 'text', True)], require)
    keys = db.execute("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=%s
    """, (oid,)).fetchall()
    require(sorted(x[0] for x in keys) == [
        'FOREIGN KEY (event_id) REFERENCES events(id)',
        'FOREIGN KEY (recipient) REFERENCES board_principals(ledger_key)',
        'PRIMARY KEY (event_id)'])
    require(db.execute("""
        SELECT count(*) FROM pg_constraint k JOIN pg_class c ON c.oid=k.confrelid
        WHERE k.conrelid=%s AND k.contype='f' AND k.convalidated
          AND c.relnamespace=(SELECT oid FROM pg_namespace WHERE nspname=current_schema())
    """, (oid,)).fetchone()[0] == 2)
    return oid


def retained_sqlite_layout(db):
    """Fingerprint the complete main schema, excluding physical page locations."""
    def rows(sql, *params):
        return [tuple(row) for row in db.execute(sql, params)]

    catalog = rows("SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name")
    tables = []
    for kind, name, _, _ in catalog:
        if kind != "table":
            continue
        columns = rows("SELECT * FROM pragma_table_xinfo(?, 'main') ORDER BY cid", name)
        foreign = rows("SELECT * FROM pragma_foreign_key_list(?, 'main') ORDER BY id,seq", name)
        indexes = []
        for _, index, unique, origin, partial in rows(
            "SELECT * FROM pragma_index_list(?, 'main') ORDER BY name", name
        ):
            keys = rows("SELECT * FROM pragma_index_xinfo(?, 'main') ORDER BY seqno", index)
            indexes.append((index, unique, origin, partial, keys))
        tables.append((name, columns, foreign, indexes))
    return sha256(json.dumps([catalog, tables], separators=(",", ":")).encode()).hexdigest()
