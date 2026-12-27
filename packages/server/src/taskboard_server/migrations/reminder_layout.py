"""Check existing watched reminders without changing installation or adoption."""

import re


INVALID = "Incompatible watched_notification_deferrals. Restore verified reminder storage."


# Keep quoted identifiers intact so a comment marker inside a name cannot
# hide a later constraint. SQLite exposes neither CHECK nor column collation
# in table_xinfo.
SQLITE_TOKENS = re.compile(
    r"""--[^\n]*|/\*.*?\*/|"(?:[^"]|"")*"|'(?:[^']|'')*'|`(?:[^`]|``)*`|\[[^\]]*\]|\w+|\S""",
    re.S,
)
RESTRICTED = "Unsupported watched_notification_deferrals constraint, collation or trigger. Review the schema."
INDEX = "Unsupported watched_notification_deferrals index. Verify the complete recipient and event key."


def require_declaration(declaration):
    tokens = [t.upper() for t in SQLITE_TOKENS.findall(declaration) if not t.startswith(("--", "/*"))]
    for i, token in enumerate(tokens):
        if token in ("CHECK", "CONFLICT", "DEFERRABLE"):
            raise ValueError(RESTRICTED)
        if token == "COLLATE" and tokens[i + 1] not in ("BINARY", '"BINARY"', "'BINARY'", "`BINARY`", "[BINARY]"):
            raise ValueError(RESTRICTED)


def require_indexes(db):
    for _, name, unique, _, partial in db.execute("PRAGMA main.index_list(watched_notification_deferrals)"):
        parts = db.execute("SELECT cid, name, desc, coll FROM pragma_index_xinfo(?, 'main') WHERE key ORDER BY seqno",
                           (name,))
        keys = [(column, descending, collation.upper()) for _, column, descending, collation in parts]
        if partial or any(column is None for column, _, _ in keys):
            raise ValueError(INDEX)
        if unique and keys != [("recipient", 0, "BINARY"), ("event_id", 0, "BINARY")]:
            raise ValueError(INDEX)


def require_sqlite(db):
    row = db.execute("""
        SELECT type, sql FROM main.sqlite_schema
        WHERE name = 'watched_notification_deferrals' COLLATE NOCASE
    """).fetchone()
    if row is None:
        return
    if row[0] != "table":
        raise ValueError(INVALID)
    columns = [tuple(r)[1:] for r in db.execute("PRAGMA main.table_xinfo(watched_notification_deferrals)")]
    references = [tuple(r)[2:7] for r in db.execute("PRAGMA main.foreign_key_list(watched_notification_deferrals)")]
    if columns not in ([
        ("recipient", "TEXT", 1, None, 1, 0),
        ("event_id", integer, 1, None, 2, 0),
        ("remind_on", "TEXT", 1, None, 0, 0),
    ] for integer in ("BIGINT", "INTEGER")) or sorted(references) != [
        ("board_principals", "recipient", "ledger_key", "NO ACTION", "NO ACTION"),
        ("events", "event_id", "id", "NO ACTION", "NO ACTION"),
    ]:
        raise ValueError(INVALID)
    require_declaration(row[1])
    require_indexes(db)
    if db.execute("""
        SELECT 1 FROM main.sqlite_schema WHERE type = 'trigger'
          AND tbl_name = 'watched_notification_deferrals' COLLATE NOCASE
    """).fetchone():
        raise ValueError(RESTRICTED)


def require(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite(connection.connection.driver_connection)
    sql = connection.exec_driver_sql
    relation = sql("""
        SELECT oid, relkind, relhasrules, relrowsecurity FROM pg_class
        WHERE oid = to_regclass('watched_notification_deferrals')
    """).first()
    if relation is None:
        return
    oid = (relation[0],)
    columns = sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef, attidentity
        FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """, oid).all()
    if relation[1:] != ("r", False, False) or columns != [
        ("recipient", "text", True, False, ""),
        ("event_id", "bigint", True, False, ""),
        ("remind_on", "text", True, False, ""),
    ]:
        raise ValueError(INVALID)
    constraints = sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s AND contype NOT IN ('n', 'u')
    """, oid).scalars().all()
    if sorted(constraints) != [
        "FOREIGN KEY (event_id) REFERENCES events(id)",
        "FOREIGN KEY (recipient) REFERENCES board_principals(ledger_key)",
        "PRIMARY KEY (recipient, event_id)",
    ] or sql("""
        SELECT 1 FROM pg_trigger WHERE tgrelid = %s AND NOT tgisinternal
    """, oid).first():
        raise ValueError(RESTRICTED)
    # A unique constraint also owns an index. Compare its actual keys,
    # collations and operator classes, independently of its name.
    if sql("""
        SELECT 1 FROM pg_index i
        JOIN pg_index pk ON pk.indrelid = i.indrelid AND pk.indisprimary
        WHERE i.indrelid = %s AND (
            i.indpred IS NOT NULL OR i.indexprs IS NOT NULL OR
            (i.indisunique AND (
                NOT i.indisvalid OR NOT i.indimmediate OR i.indkey <> pk.indkey OR
                i.indnkeyatts <> pk.indnkeyatts OR i.indcollation <> pk.indcollation OR
                i.indclass <> pk.indclass OR i.indoption <> pk.indoption
            ))
        )
    """, oid).first():
        raise ValueError(INDEX)
