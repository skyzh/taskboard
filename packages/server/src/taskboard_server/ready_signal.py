#!/usr/bin/env python3
"""Read one owned Ready queue and maintain an opt-in signal outbox."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from taskboard_client.work import nonblank
from taskboard_server import signal_store
from tasks_core import current_tasks_sql, timestamp
from tasks_notification_log import outbox_receipt, publish_after_sender
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import read, table_columns


SCHEMA = (
    """
    CREATE TABLE scope (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        ledger TEXT NOT NULL,
        owner TEXT NOT NULL,
        board_url TEXT NOT NULL,
        through_event INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE signals (
        event_id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL,
        ready_at TEXT NOT NULL,
        receipt TEXT UNIQUE,
        acknowledged_at TEXT
    )
    """,
)


def connect(path, mode):
    connection = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def parse_board_url(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or "?" in value or "#" in value or any(character.isspace() for character in value)):
        raise argparse.ArgumentTypeError("use the exact credential-free HTTPS Taskboard URL")
    return value.rstrip("/")


def positive_event(value):
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 0 < number < 2**63:
        raise argparse.ArgumentTypeError("use a positive SQLite event ID")
    return number


def _snapshot(connection, owner, after):
    through = connection.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    if through < after:
        raise ValueError("Ledger history is behind this outbox. Check the source before continuing.")
    visibility, bindings = ring1.visibility(connection, "tasks.project_prefix", None)
    if table_columns(connection, "board_settings") and "project_prefix" in table_columns(connection, "tasks"):
        visibility = f"({visibility}) AND {projects.cue_event_sql('tasks.project_prefix', 'events.id')}"
    rows = connection.execute(
        current_tasks_sql(connection) + f"""
        WHERE tasks.dri = ? AND events.state = 'ready' AND events.id > ? AND {visibility}
        ORDER BY events.id
        """,
        (owner, after, *bindings),
    ).fetchall()
    return through, rows


def initialize(state_path, ledger_path, owner, board_url, through, *, outbox_factory=connect):
    # Create privately and publish only a complete, committed sidecar.
    with TemporaryDirectory(prefix=".ready-outbox-", dir=state_path.parent) as scratch:
        staged = Path(scratch) / "outbox.sqlite"
        with closing(outbox_factory(staged, "rwc")) as connection, connection:
            staged.chmod(0o600)
            connection.execute("BEGIN")
            for statement in SCHEMA:
                connection.execute(statement)
            connection.execute("INSERT INTO scope VALUES (1, ?, ?, ?, ?)", (str(ledger_path), owner, board_url, through))
        os.link(staged, state_path)
    return {"through_event": through}


def read_scope(connection, ledger_path, owner, board_url):
    scope = connection.execute(
        "SELECT ledger, owner, board_url, through_event FROM scope WHERE singleton = 1"
    ).fetchone()
    if scope is None or tuple(scope)[:3] != (str(ledger_path), owner, board_url):
        raise ValueError("Outbox scope differs from the supplied ledger, owner, or board URL.")
    return scope["through_event"]


def signal(owner, board_url, event_id, task_id, ready_at):
    return {
        "event_id": event_id,
        "task_id": f"T-{task_id}",
        "owner": owner,
        "task_url": f"{board_url}/#task-{task_id}",
        "ready_at": ready_at,
    }


def import_outbox(db, source, *, ledger_path, board_url, owner):
    """Import once inside the operator's transaction against a verified original ledger."""
    through = read_scope(source, ledger_path, owner, board_url)
    if not 0 <= through <= signal_store.through_event(db):
        raise ValueError("Ready outbox baseline differs from the board history.")
    _initialize_scope(db, owner, board_url, through)
    count = 0
    for row in source.execute("SELECT event_id, task_id, ready_at, receipt, acknowledged_at FROM signals ORDER BY event_id"):
        event = db.execute("SELECT task_id, at, state FROM events WHERE id = ?", (row["event_id"],)).fetchone()
        if (row["event_id"] > through or not event or tuple(event) != (row["task_id"], row["ready_at"], "ready")
                or (row["receipt"] is None) != (row["acknowledged_at"] is None)):
            raise ValueError("Ready outbox entry differs from its source event.")
        db.execute("INSERT INTO ready_signals VALUES (?, ?, ?, ?, ?, ?)", (owner, *row))
        count += 1
    return count


def _initialize_scope(db, owner, board_url, through):
    if not db.execute(
        "INSERT INTO ready_signal_scopes VALUES (?, ?, ?) ON CONFLICT (owner) DO NOTHING",
        (owner, board_url, through),
    ).rowcount:
        raise ValueError("Ready outbox already initialized for this owner.")
    return {"through_event": through}


class Queue:
    """A legacy file has one owner. A shared outbox partitions rows by owner."""

    def __init__(self, ledger, state, owner, board_url):
        self.ledger = ledger
        self.state = state
        self.owner = owner
        self.board_url = board_url
        self.shared = ledger is state
        self.table = "ready_signals" if self.shared else "signals"
        self.scope = "owner = ?" if self.shared else "1 = 1"
        self.bindings = (owner,) if self.shared else ()

    def scan(self, after):
        through, rows = _snapshot(self.ledger, self.owner, after)
        queued = []
        for row in rows:
            values = (row["event_id"], row["id"], row["at"])
            if self.shared:
                inserted = self.state.execute(
                    "INSERT INTO ready_signals (owner, event_id, task_id, ready_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (owner, event_id) DO NOTHING", (self.owner, *values))
            else:
                inserted = self.state.execute(
                    "INSERT INTO signals (event_id, task_id, ready_at) VALUES (?, ?, ?) "
                    "ON CONFLICT (event_id) DO NOTHING", values)
            if inserted.rowcount:
                queued.append(signal(self.owner, self.board_url, *values))
        if self.shared:
            self.state.execute("UPDATE ready_signal_scopes SET through_event = ? WHERE owner = ?", (through, self.owner))
        else:
            self.state.execute("UPDATE scope SET through_event = ? WHERE singleton = 1", (through,))
        return {"through_event": through, "queued": queued}

    def rows(self, event_id, pending=False):
        query = (f"SELECT event_id, task_id, ready_at, receipt, acknowledged_at FROM {self.table} "
                 f"WHERE {self.scope}")
        bindings = self.bindings
        if event_id is not None:
            query += " AND event_id = ?"
            bindings += (event_id,)
        if pending:
            query += " AND receipt IS NULL"
        return self.state.execute(query + " ORDER BY event_id", bindings).fetchall()

    def pending(self, after, event_id):
        rows = self.rows(event_id, pending=True)
        if not rows:
            return []
        through, ready = _snapshot(self.ledger, self.owner, rows[0]["event_id"] - 1)
        if through < after:
            raise ValueError("Ledger history is behind this outbox. Check the source before continuing.")
        eligible = {(row["event_id"], row["id"]) for row in ready}
        return [
            signal(self.owner, self.board_url, row["event_id"], row["task_id"], row["ready_at"])
            for row in rows if (row["event_id"], row["task_id"]) in eligible
        ]

    def observations(self, after, event_id):
        eligible = {item["event_id"] for item in self.pending(after, event_id)}
        for row in self.rows(event_id):
            task = self.ledger.execute("SELECT * FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            if task is None:
                raise ValueError("The outbox source task is missing from the ledger.")
            yield outbox_receipt(
                "ready", row["event_id"], projects.row_reference(task), row["ready_at"], self.owner,
                pending=row["event_id"] in eligible, confirmation=row["acknowledged_at"] if row["receipt"] else None,
            )

    def acknowledge(self, event_id, receipt):
        existing = self.rows(event_id)
        if not existing:
            raise ValueError("This event was not queued in the outbox.")
        if existing[0]["receipt"] is not None and existing[0]["receipt"] != receipt:
            raise ValueError("This event already has a different delivery receipt.")
        if self.state.execute(
            f"SELECT 1 FROM {self.table} WHERE {self.scope} AND receipt = ? AND event_id <> ?",
            (*self.bindings, receipt, event_id),
        ).fetchone():
            raise ValueError("This delivery receipt already belongs to another event.")
        self.state.execute(
            f"UPDATE {self.table} SET receipt = ?, acknowledged_at = ? "
            f"WHERE {self.scope} AND event_id = ? AND receipt IS NULL",
            (receipt, timestamp(), *self.bindings, event_id),
        )
        return {"acknowledged_event": event_id}

    def dispatch(self, after, args):
        if args.command == "export-log":
            observation = next(self.observations(after, args.event_id), None)
            if observation is None:
                raise ValueError("This event was not queued in the outbox.")
            return observation, None
        event_id = None if args.command == "scan" else args.event_id
        if args.command == "pending":
            result = {"pending": self.pending(after, event_id)}
        elif args.command == "scan":
            result = self.scan(after)
        elif args.command == "ack":
            result = self.acknowledge(event_id, args.receipt)
        else:
            raise ValueError("Unknown Ready outbox operation.")
        return result, list(self.observations(after, event_id)) if args.record_project_log else None


def _dispatch(db, args):
    if args.command == "init":
        return _initialize_scope(db, args.owner, args.board_url, signal_store.through_event(db)), None
    row = db.execute(
        "SELECT through_event FROM ready_signal_scopes WHERE owner = ? AND board_url = ?",
        (args.owner, args.board_url),
    ).fetchone()
    if row is None:
        raise ValueError("Outbox scope differs from the supplied owner or board URL.")
    return Queue(db, db, args.owner, args.board_url).dispatch(row[0], args)


def execute_shared(db, args):
    return signal_store.operate(db, args, _dispatch)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    signal_store.add_storage_options(parser)
    parser.add_argument("--owner", required=True, type=nonblank, help="Exact owned-queue ledger key")
    parser.add_argument("--board-url", required=True, type=parse_board_url)
    parser.add_argument("--record-project-log", action="store_true",
                        help="Publish sanitized observations to this same writable Taskboard ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a quiet baseline of the current ledger")
    commands.add_parser("scan", help="Queue new, currently owned Ready events once")
    view = commands.add_parser("pending", help="Read queued records still eligible for delivery")
    view.add_argument("--event-id", type=positive_event)
    export = commands.add_parser("export-log", help="Export one sanitized observation for the project notification log")
    export.add_argument("--event-id", type=positive_event, required=True)
    ack = commands.add_parser("ack", help="Record the confirmed delivery receipt for one event")
    ack.add_argument("--event-id", type=positive_event, required=True)
    ack.add_argument("--receipt", type=nonblank, required=True)
    return parser.parse_args()


def execute(args):
    return signal_store.run(args, execute_shared, execute_on)


def execute_on(args, runtime, binding, *, outbox_factory=connect):
    if getattr(args, "shared_outbox", False):
        with runtime.connection() as db:
            return execute_shared(db, args)
    state_path = args.state.expanduser().absolute()
    if state_path.is_symlink():
        raise ValueError("Outbox must be a separate regular file, without a symlink.")
    with runtime.connection() as ledger, read(ledger):
        if args.command == "init":
            through = signal_store.through_event(ledger)
            return initialize(state_path, binding, args.owner, args.board_url, through, outbox_factory=outbox_factory)
        if not state_path.is_file() or state_path.stat().st_mode & 0o077:
            raise ValueError("Initialize a private outbox file before using this command.")
        read_only = args.command in ("pending", "export-log")
        with closing(outbox_factory(state_path, "ro" if read_only else "rw")) as outbox, outbox:
            outbox.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            after = read_scope(outbox, binding, args.owner, args.board_url)
            result, receipts = Queue(ledger, outbox, args.owner, args.board_url).dispatch(after, args)
    return publish_after_sender(result, runtime.connection, receipts) if receipts is not None else result


def main():
    args = arguments()
    try:
        result = execute(args)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"ready-signal: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result if args.command == "export-log" else {"schema_version": 1, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
