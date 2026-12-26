"""Preserve private FYI snapshots, including revisions written before 0018."""

from collections import Counter
from datetime import datetime
from itertools import zip_longest
import json
import re
from urllib.parse import urlsplit

from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError

import tasks_fyi
from tasks_storage import SCHEMA_REVISION_TABLE

TABLE = "attention_fyi_revisions"
PARENT = "attention_requests"
INVALID = "Invalid attention_fyi_revisions history or layout. Stop for operator review."
MISSING = "Missing attention_fyi_revisions. Verify ledger custody before first use or restore."
EDITS = "SELECT id, scope, actor, operation, record_type, record_id, at FROM audit_events WHERE operation='edit-fyi'"
EARLY = ["id", "task_id", "sender", "recipient", "reason", "links", "raised_at", "handled_at"]


class MissingHistory(Exception):
    pass


def install(connection):
    connection.exec_driver_sql(tasks_fyi.SCHEMA.replace("IF NOT EXISTS ", ""))


def sqlite_layout(run):
    if run("""SELECT 1 FROM temp.sqlite_schema WHERE name COLLATE NOCASE IN
              ('attention_requests','attention_fyi_revisions','audit_events')""").first():
        raise ValueError(INVALID)
    if run("""SELECT 1 FROM main.sqlite_schema WHERE type != 'table'
              AND name COLLATE NOCASE IN ('attention_requests','audit_events')""").first():
        raise ValueError(INVALID)
    row = run("SELECT type, sql FROM main.sqlite_schema WHERE name=? COLLATE NOCASE", (TABLE,)).first()
    if row is None:
        return None
    if row[0] != "table" or not row[1]:
        raise ValueError(INVALID)
    ddl = row[1].replace('"attention_requests"', PARENT).replace('"attention_fyi_revisions"', TABLE)
    expected = tasks_fyi.SCHEMA.replace("IF NOT EXISTS ", "")
    tagged = expected.replace("PRIMARY KEY", "tags TEXT NOT NULL DEFAULT '[]', PRIMARY KEY")
    # SQLite appends a new column before the table constraints.
    def tokens(text):
        return re.findall(r"\w+|[^\s]", text.lower())

    if tokens(ddl) not in (tokens(expected), tokens(tagged)):
        raise ValueError(INVALID)
    if [index[3] for index in run("PRAGMA main.index_list(attention_fyi_revisions)") if index[2]] != ["pk"]:
        raise ValueError(INVALID)
    if tokens(ddl) == tokens(tagged):
        if run("PRAGMA main.table_info(attention_fyi_revisions)").all()[-1][4] != "'[]'":
            raise ValueError(INVALID)
        return True
    return False


def postgres_layout(run):
    for name in (PARENT, "audit_events", TABLE):
        present = run("""
            SELECT relnamespace=current_schema()::regnamespace AND relkind='r' AND relpersistence='p'
            FROM pg_class WHERE oid=to_regclass(%s)
        """, (name,)).scalar()
        if present is False:
            raise ValueError(INVALID)
        if name == TABLE and present is None:
            return None
    columns = run("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND attidentity=''
               AND attgenerated='' AND attcollation=t.typcollation, pg_get_expr(d.adbin,d.adrelid)
        FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE attrelid='attention_fyi_revisions'::regclass AND attnum>0 AND NOT attisdropped
        ORDER BY attnum
    """).all()
    expected = [(key, "bigint" if key in ("request_id", "revision") else "text", True, None)
                for key in ("request_id", "revision", "reason", "links", "superseded_at")]
    if columns not in (expected, expected + [("tags", "text", True, "'[]'::text")]):
        raise ValueError(INVALID)
    constraints = run("""
        SELECT pg_get_constraintdef(oid), convalidated AND NOT condeferrable
        FROM pg_constraint WHERE conrelid='attention_fyi_revisions'::regclass AND contype IN ('p','u','f','c','x')
    """).all()
    if len(constraints) != 3 or {key for key, valid in constraints if valid} != {
        "PRIMARY KEY (request_id, revision)", "FOREIGN KEY (request_id) REFERENCES attention_requests(id)",
        "CHECK ((revision >= 0))",
    }:
        raise ValueError(INVALID)
    if run("""SELECT indisprimary AND indisvalid AND indisready AND indimmediate
              FROM pg_index WHERE indrelid='attention_fyi_revisions'::regclass AND indisunique""").all() != [(True,)]:
        raise ValueError(INVALID)
    return len(columns) == 6


def check_text(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(INVALID)
    value.encode("utf-8")


def payload(reason, links, tags, at):
    for text in (reason, links, tags, at):
        check_text(text)
    if datetime.fromisoformat(at).tzinfo is None:
        raise ValueError(INVALID)
    tags = json.loads(tags)
    if not isinstance(tags, list) or len(tags) > 20:
        raise ValueError(INVALID)
    for tag in tags:
        check_text(tag)
        if len(tag) > 120:
            raise ValueError(INVALID)
    links = json.loads(links)
    if not isinstance(links, list):
        raise ValueError(INVALID)
    for pair in links:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(INVALID)
        label, url = pair
        check_text(label)
        check_text(url)
        parts = urlsplit(url)
        if (len(label) > 160 or len(url) > 2000 or parts.scheme not in ("http", "https")
                or not parts.hostname or parts.username is not None):
            raise ValueError(INVALID)


def validate_history(run, tagged, audited):
    # Legacy snapshots need no audit. Every surviving edit needs a distinct
    # witness, even when multiple edits share the same second.
    edits = Counter()
    for _, scope, actor, _, kind, number, at in (run(EDITS) if audited else ()):
        if scope != "private" or kind != "attention_request":
            raise ValueError(INVALID)
        edits[number, actor, at] += 1
    tags = "p.tags" if tagged else "'[]'"
    for number, sender, recipient, reason, links, labels, raised, task in run(f"""
        SELECT p.id,p.sender,p.recipient,p.reason,p.links,{tags},p.raised_at,t.id FROM attention_requests p
        LEFT JOIN tasks t ON t.id=p.task_id WHERE p.intent='fyi'
    """):
        if task is None or type(number) is not int or number <= 0:
            raise ValueError(INVALID)
        check_text(sender)
        check_text(recipient)
        payload(reason, links, labels, raised)
    tags = "r.tags" if tagged else "'[]'"
    previous, expected = None, 0
    for number, revision, reason, links, labels, at, sender, intent in run(f"""
        SELECT r.request_id,r.revision,r.reason,r.links,{tags},r.superseded_at,p.sender,p.intent
        FROM attention_fyi_revisions r LEFT JOIN attention_requests p ON p.id=r.request_id
        ORDER BY r.request_id,r.revision
    """):
        if number != previous:
            previous, expected = number, 0
        if intent != "fyi" or type(number) is not int or type(revision) is not int or revision != expected:
            raise ValueError(INVALID)
        payload(reason, links, labels, at)
        expected += 1
        key = str(number), sender, at
        if edits[key]:
            edits[key] -= 1
    if any(edits.values()):
        raise ValueError(INVALID)


def require_legacy_indexes(connection):
    # 0018 creates both names IF NOT EXISTS. Check the whole namespace, not
    # just the indexes attached to the parent. request_key does not exist yet.
    run = connection.exec_driver_sql
    if connection.dialect.name == "sqlite":
        if any(row[2] for row in run("PRAGMA main.index_list(attention_requests)")):
            raise ValueError(INVALID)
        names = "name COLLATE NOCASE IN ('attention_recipient','attention_request_key')"
        if run(f"SELECT 1 FROM temp.sqlite_schema WHERE {names}").first():
            raise ValueError(INVALID)
        for kind, name, table, ddl in run(f"SELECT type,name,tbl_name,sql FROM main.sqlite_schema WHERE {names}"):
            if ((kind, name, table) != ("index", "attention_recipient", PARENT)
                    or " ".join((ddl or "").split()) !=
                    "CREATE INDEX attention_recipient ON attention_requests (recipient, id)"):
                raise ValueError(INVALID)
        return

    # Include constraint-backed, partial and expression indexes, which may
    # not all appear in reflected column lists.
    if run("""SELECT 1 FROM pg_index WHERE indrelid='attention_requests'::regclass
              AND (indisunique OR indisexclusion) AND NOT indisprimary""").first():
        raise ValueError(INVALID)
    for name, valid, ddl in run("""
        SELECT c.relname, c.relnamespace=current_schema()::regnamespace
               AND i.indrelid='attention_requests'::regclass AND i.indisvalid
               AND i.indisready AND i.indislive AND NOT i.indisunique,
               pg_get_indexdef(i.indexrelid)
        FROM pg_class c LEFT JOIN pg_index i ON i.indexrelid=c.oid
        WHERE c.relnamespace IN (current_schema()::regnamespace, pg_my_temp_schema())
          AND c.relname IN ('attention_recipient','attention_request_key')
    """):
        if name != "attention_recipient" or not valid or ddl.partition(" USING ")[2] != "btree (recipient, id)":
            raise ValueError(INVALID)


def require_legacy_requests(connection, catalog, columns, tagged):
    require_legacy_indexes(connection)
    # Only the known predecessor missing all three 0018 request fields.
    # Existing requests survive with NULL intent. Never guess who sent an FYI.
    names = EARLY + ["answer", "canceled_at", "remind_on", "unblocks_task_id", "resolved_by"]
    if list(columns) != names + (["tags"] if tagged else []):
        raise ValueError(INVALID)
    integer = "INTEGER" if connection.dialect.name == "sqlite" else "BIGINT"
    for name in names:
        col = columns[name]
        expected = integer if name in ("id", "task_id", "unblocks_task_id") else "TEXT"
        if str(col["type"]) != expected or (name != "id" and col["nullable"] != (name in names[7:])):
            raise ValueError(INVALID)
    keys = catalog.get_foreign_keys(PARENT)
    if len(keys) != 2 or {tuple(key["constrained_columns"]) for key in keys
                          if key["referred_table"] == "tasks" and key["referred_columns"] == ["id"]} != {
        ("task_id",), ("unblocks_task_id",),
    }:
        raise ValueError(INVALID)
    run = connection.exec_driver_sql
    if (not catalog.has_table("audit_events")
            or run("SELECT 1 FROM attention_fyi_revisions LIMIT 1").first()
            or run(EDITS + " LIMIT 1").first()
            or run("""SELECT 1 FROM attention_requests p LEFT JOIN tasks t ON t.id=p.task_id
                      WHERE t.id IS NULL LIMIT 1""").first()):
        raise ValueError(INVALID)


def missing(connection, *, seed=False, tagged_required=False, exhaustive=False, upgrading_requests=False):
    run = connection.exec_driver_sql
    catalog = inspect(connection)
    try:
        tagged = sqlite_layout(run) if connection.dialect.name == "sqlite" else postgres_layout(run)
        if tagged is None:
            tables = {name.lower() for name in catalog.get_table_names()}
            if not seed or tables.intersection({SCHEMA_REVISION_TABLE, "task_goals", "ticket_rollouts"}):
                raise MissingHistory
            if PARENT in tables and (
                [c["name"] for c in catalog.get_columns(PARENT)] != EARLY
                or catalog.get_pk_constraint(PARENT)["constrained_columns"] != ["id"]
            ):
                raise MissingHistory
            if "audit_events" in tables and run(EDITS + " LIMIT 1").first():
                raise MissingHistory
            return True
        if not catalog.has_table(PARENT) or catalog.get_pk_constraint(PARENT)["constrained_columns"] != ["id"]:
            raise ValueError(INVALID)
        columns = {c["name"]: c for c in catalog.get_columns(PARENT)}
        if not set(EARLY).issubset(columns):
            raise ValueError(INVALID)
        if tagged != ("tags" in columns) or (tagged_required and not tagged):
            raise ValueError(INVALID)
        if tagged:
            col = columns["tags"]
            if col["nullable"] or str(col["type"]) != "TEXT" or col["default"] not in ("'[]'", "'[]'::text"):
                raise ValueError(INVALID)
        if "intent" not in columns:
            if not upgrading_requests:
                raise ValueError(INVALID)
            require_legacy_requests(connection, catalog, columns, tagged)
            return False
        if exhaustive:
            # Before 0022 an untouched SQLite ledger may have no audit table.
            audited = catalog.has_table("audit_events")
            if not audited and (tagged_required or connection.dialect.name != "sqlite"):
                raise ValueError(INVALID)
            validate_history(run, tagged, audited)
    except MissingHistory:
        raise ValueError(MISSING) from None
    except (DBAPIError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(INVALID) from None
    return False


def verify_copy(source, destination):
    for table, order in ((PARENT, "id"), (TABLE, "request_id,revision"), ("audit_events", "id")):
        if table == "audit_events":
            left = right = EDITS
            if not source.execute("SELECT 1 FROM sqlite_schema WHERE name='audit_events' COLLATE NOCASE").fetchone():
                if destination.execute(EDITS + " LIMIT 1").fetchone():
                    raise ValueError("Copied FYI history differs from source.")
                continue
        else:
            columns = [row[1] for row in source.execute(f"PRAGMA table_info({table})")]
            left = right = "SELECT " + ",".join('"' + c.replace('"', '""') + '"' for c in columns)
            if "tags" not in columns and "tags" in destination.columns(table):
                left += ", '[]'"
                right += ", tags"
            left += f" FROM {table}"
            right += f" FROM {table}"
        rows = zip_longest(source.execute(left + " ORDER BY " + order), destination.execute(right + " ORDER BY " + order))
        if any(a is None or b is None or tuple(a) != tuple(b) for a, b in rows):
            raise ValueError("Copied FYI history differs from source.")
