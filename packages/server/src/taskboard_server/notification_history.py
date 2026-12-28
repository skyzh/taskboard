"""Optional service check for the notification table on an existing shared board."""
import os

from tasks_extensions import SCHEMA
from taskboard_server.migrations.checklist import tokens
from taskboard_server.migrate import sqlite_engine, postgres_engine

OPTION = "TASKS_REQUIRE_NOTIFICATION_SCHEMA"


class Refused(ValueError):
    def __init__(self, reason):
        super().__init__(
            f"{OPTION} cannot verify extension_notifications ({reason}). "
            "Stop setup and verify the ledger, schema and known history before retrying."
        )


def require(condition, reason="unsupported layout"):
    if not condition:
        raise Refused(reason)


def configured(unsupported):
    schema = os.environ.get(OPTION)
    if schema is None:
        return None
    require(not unsupported, "unsupported service mode")
    require(schema and schema == schema.strip(), "invalid schema")
    return Existing(schema)


def ordinary_columns(db, relation, expected):
    fields = db.execute("""
        SELECT attname, format_type(atttypid,atttypmod), attnotnull,
               attgenerated::text, attidentity::text, atthasdef
        FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped
        ORDER BY attnum
    """, (relation,)).fetchall()
    require(fields == [(*field, '', '', False) for field in expected])


def sqlite_layout(db):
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


def pg_layout(db, schema, phase):
    from psycopg import errors, sql

    require(db.execute("SELECT current_schema()").fetchone()[0] == schema, "wrong schema")
    if phase == "locked":
        try:
            db.execute(sql.SQL("LOCK TABLE {}.extension_notifications IN ACCESS SHARE MODE").format(
                sql.Identifier(schema)
            ))
        except errors.UndefinedTable:
            raise Refused("missing table") from None
    row = db.execute("""
        SELECT oid FROM pg_class WHERE oid=to_regclass('extension_notifications')
          AND relnamespace=(SELECT oid FROM pg_namespace WHERE nspname=current_schema()) AND relkind='r'
          AND relpersistence='p' AND NOT relispartition AND NOT relrowsecurity
    """).fetchone()
    require(row, "missing or unsupported table")
    oid = row[0]
    ordinary_columns(db, oid, [('event_id','bigint',True), ('recipient','text',True)])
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


class Existing:
    def __init__(self, schema):
        self.schema = schema

    def require_file(self, path):
        require(self.schema == "main", "wrong schema")
        require(path.is_file(), "storage unavailable")

    def early(self, path, dsn):
        if not dsn:
            self.require_file(path)
        engine = postgres_engine(dsn) if dsn else sqlite_engine(path, readonly=True)
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" if dsn else "BEGIN"
                )
                self.check(connection, "early")
        except Refused:
            raise
        except Exception:
            raise Refused("storage unavailable") from None
        finally:
            engine.dispose()

    def check(self, connection, phase):
        db = connection.connection.driver_connection
        if connection.dialect.name == "sqlite":
            sqlite_layout(db)
            marker = db.execute("PRAGMA main.schema_version").fetchone()[0]
        else:
            if phase in ("before", "locked"):
                require(db.execute("SHOW transaction_isolation").fetchone()[0] == "read committed",
                        "writer needs read committed")
            marker = pg_layout(db, self.schema, phase)
        if phase == "early":
            self.marker = marker
        elif phase != "post":
            require(marker == self.marker, "catalog changed")
