"""Check an explicitly required wake member table before service preparation."""
import os
import sqlite3

REQUIRE = 'TASKS_REQUIRE_MEMBER_SCHEMA'
BASE = 'id recipient project task_id ticket cue_kind cue_key source_event_id receipt_ref acceptance observed_at'.split()
LINKS = {('recipient', 'board_principals', 'ledger_key'), ('project', 'projects', 'prefix'), ('task_id', 'tasks', 'id')}


def need(value):
    if not value:
        raise ValueError(
            f"{REQUIRE} requires an existing inbox_wake_members table. Stop and verify the ledger and schema."
        )


def schema():
    expected = os.environ.get(REQUIRE)
    if expected is not None:
        need(expected.strip() and expected == expected.strip())
    return expected


def require(db, expected, *, locked=False):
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
    need(LINKS <= links)
    shape = {name: (kind, bool(required), bool(pk), bool(hidden))
             for name, kind, required, pk, hidden in cols}
    for key in BASE:
        kind = 'bigint' if key in ('task_id', 'source_event_id') else 'text'
        required = key != 'source_event_id' and not (key == 'id' and sqlite)
        need(shape.get(key) == (kind, required, key == 'id', False))
    for key in ('presence_gate', 'presence_observed_at'):
        if key in shape:
            need(shape[key] == ('text', False, False, False))
    if sqlite:
        return db.execute("PRAGMA main.schema_version").fetchone()[0]
    return rel[1]
