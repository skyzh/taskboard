#!/usr/bin/env python3
"""Offer one notice per recorded ticket merge and retain confirmed delivery receipts."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from taskboard_client.work import nonblank
from taskboard_server import signal_store
from tasks_core import current_tasks_sql, timestamp
import tasks_merges as merges
from tasks_notification_log import outbox_receipt, publish_after_sender
import tasks_projects as projects
from tasks_storage import read
from .ready_signal import connect, parse_board_url, positive_event


SCHEMA = (
    """
    CREATE TABLE scope (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        ledger TEXT NOT NULL,
        board_url TEXT NOT NULL,
        after_event INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE deliveries (
        task_id INTEGER NOT NULL,
        squash TEXT NOT NULL,
        event_id INTEGER NOT NULL UNIQUE,
        owner TEXT NOT NULL,
        receipt TEXT NOT NULL UNIQUE,
        delivered_at TEXT NOT NULL,
        PRIMARY KEY (task_id, squash)
    )
    """,
)


def initialize(state_path, ledger_path, board_url, after, *, outbox_factory=connect):
    with TemporaryDirectory(prefix=".merge-outbox-", dir=state_path.parent) as scratch:
        staged = Path(scratch) / "outbox.sqlite"
        with closing(outbox_factory(staged, "rwc")) as db, db:
            staged.chmod(0o600)
            db.execute("BEGIN")
            for statement in SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO scope VALUES (1, ?, ?, ?)", (str(ledger_path), board_url, after))
        os.link(staged, state_path)
    return {"after_event": after}


def read_scope(outbox, ledger_path, board_url):
    scope = outbox.execute("SELECT * FROM scope WHERE singleton = 1").fetchone()
    if scope is None or (scope["ledger"], scope["board_url"]) != (str(ledger_path), board_url):
        raise ValueError("Outbox scope differs from the supplied ledger or board URL.")
    return scope["after_event"]


def merged_rows(ledger, after, event_id=None):
    # Find the first accepted receipt for the ticket and landed commit, including
    # history before the baseline, so replaying an older receipt stays quiet.
    return ledger.execute(
        f"""
        WITH {merges.ACCEPTED_SQUASHES},
        current_tasks AS ({current_tasks_sql(ledger)})
        SELECT current_tasks.id, current_tasks.dri, current_tasks.state,
               current_tasks.project_prefix, current_tasks.project_number,
               accepted.squash, accepted.merged_event AS event_id, events.at AS merged_at
        FROM accepted_squashes AS accepted JOIN current_tasks ON current_tasks.id = accepted.task_id
        JOIN events ON events.id = accepted.merged_event
        WHERE accepted.merged_event > ?
          AND (? IS NULL OR accepted.merged_event = ?)
        ORDER BY accepted.merged_event
        """, (after, event_id, event_id),
    )


def eligible_owner(row):
    return row["dri"] if row["dri"] and row["state"] != "done" else None


def _table(ledger, outbox):
    return "merge_deliveries" if ledger is outbox else "deliveries"


def pending(ledger, outbox, after, board_url, event_id):
    pending_notices = []
    for row in merged_rows(ledger, after, event_id):
        if eligible_owner(row) is None:
            continue
        if outbox.execute(
            f"SELECT 1 FROM {_table(ledger, outbox)} WHERE task_id = ? AND squash = ?", (row["id"], row["squash"]),
        ).fetchone():
            continue
        pending_notices.append({
            "event_id": row["event_id"], "task_id": projects.row_reference(row), "owner": row["dri"],
            "task_url": f"{board_url}/#task-{projects.anchor(row)}", "squash": row["squash"],
            "merged_at": row["merged_at"],
        })
    return {"pending": pending_notices}


def log_observation(row, ledger, outbox):
    sent = outbox.execute(f"SELECT owner, delivered_at FROM {_table(ledger, outbox)} WHERE event_id = ?", (row["event_id"],)).fetchone()
    recipient = sent["owner"] if sent else eligible_owner(row)
    return outbox_receipt(
        "merge", row["event_id"], projects.row_reference(row), row["merged_at"], recipient,
        pending=sent is None and recipient is not None, confirmation=sent["delivered_at"] if sent else None,
    )


def export_log(ledger, outbox, after, event_id):
    row = merged_rows(ledger, after, event_id).fetchone()
    if row is None:
        raise ValueError("This event is not an accepted merge receipt in this outbox.")
    observation = log_observation(row, ledger, outbox)
    if observation["recipient"] is None:
        raise ValueError("This event has no pending offer or confirmed send.")
    return observation


def acknowledge(ledger, outbox, after, event_id, owner, receipt):
    row = merged_rows(ledger, after, event_id).fetchone()
    if row is None:
        raise ValueError("This event is not an accepted merge receipt in this outbox.")
    key = (row["id"], row["squash"])
    table = _table(ledger, outbox)
    existing = outbox.execute(f"SELECT owner, receipt FROM {table} WHERE task_id = ? AND squash = ?", key).fetchone()
    if existing is not None:
        if tuple(existing) != (owner, receipt):
            raise ValueError("This ticket merge already has a different delivery receipt.")
    else:
        if outbox.execute(f"SELECT 1 FROM {table} WHERE receipt = ?", (receipt,)).fetchone():
            raise ValueError("This delivery receipt already belongs to another event.")
        outbox.execute(
            f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?)",
            (*key, event_id, owner, receipt, timestamp()),
        )
    return {"acknowledged_event": event_id}


def _initialize_scope(db, board_url, after):
    if not db.execute(
        "INSERT INTO merge_signal_scope VALUES (1, ?, ?) ON CONFLICT (singleton) DO NOTHING", (board_url, after)
    ).rowcount:
        raise ValueError("Merge outbox already initialized.")
    return {"after_event": after}


def import_outbox(db, source, *, ledger_path, board_url):
    """Preserve the first accepted merge and original recipient, even after a handoff."""
    after = read_scope(source, ledger_path, board_url)
    if not 0 <= after <= signal_store.through_event(db):
        raise ValueError("Merge outbox baseline differs from the board history.")
    _initialize_scope(db, board_url, after)
    count = 0
    for row in source.execute("SELECT task_id, squash, event_id, owner, receipt, delivered_at FROM deliveries"):
        event = merged_rows(db, after, row["event_id"]).fetchone()
        if not event or (event["id"], event["squash"]) != (row["task_id"], row["squash"]):
            raise ValueError("Merge outbox entry differs from its source event.")
        db.execute("INSERT INTO merge_deliveries VALUES (?, ?, ?, ?, ?, ?)", tuple(row))
        count += 1
    return count


def _operation(ledger, outbox, after, args):
    if signal_store.through_event(ledger) < after:
        raise ValueError("Ledger history is behind the merge outbox baseline.")
    if args.command == "export-log":
        return export_log(ledger, outbox, after, args.event_id), None
    if args.command == "pending":
        result = pending(ledger, outbox, after, args.board_url, args.event_id)
    elif args.command == "ack":
        result = acknowledge(ledger, outbox, after, args.event_id, args.owner, args.receipt)
    else:
        raise ValueError("Unknown merge outbox operation.")
    receipts = None
    if args.record_project_log:
        receipts = [log_observation(row, ledger, outbox) for row in merged_rows(ledger, after, args.event_id)]
    return result, receipts


def _dispatch(db, args):
    if args.command == "init":
        db.execute("SELECT 1 FROM merge_candidates LIMIT 0")
        return _initialize_scope(db, args.board_url, signal_store.through_event(db)), None
    row = db.execute("SELECT after_event FROM merge_signal_scope WHERE singleton = 1 AND board_url = ?",
                     (args.board_url,)).fetchone()
    if row is None:
        raise ValueError("Outbox scope differs from the supplied board URL.")
    return _operation(db, db, row[0], args)


def execute_shared(db, args):
    return signal_store.operate(db, args, _dispatch)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    signal_store.add_storage_options(parser)
    parser.add_argument("--board-url", type=parse_board_url, required=True)
    parser.add_argument("--record-project-log", action="store_true",
                        help="Publish sanitized observations to this same writable Taskboard ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Start from the current event history without waking old work")
    view = commands.add_parser("pending", help="Offer undelivered merges to each ticket's current owner")
    view.add_argument("--event-id", type=positive_event)
    export = commands.add_parser("export-log", help="Export one sanitized observation for the project notification log")
    export.add_argument("--event-id", type=positive_event, required=True)
    ack = commands.add_parser("ack", help="Record the confirmed external delivery of one offer")
    ack.add_argument("--event-id", type=positive_event, required=True)
    ack.add_argument("--owner", type=nonblank, required=True, help="Exact ledger key of the verified recipient")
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
            ledger.execute("SELECT 1 FROM merge_candidates LIMIT 0")
            return initialize(state_path, binding, args.board_url, through, outbox_factory=outbox_factory)
        if not state_path.is_file() or state_path.stat().st_mode & 0o077:
            raise ValueError("Initialize a private outbox file before using this command.")
        read_only = args.command in ("pending", "export-log")
        with closing(outbox_factory(state_path, "ro" if read_only else "rw")) as outbox, outbox:
            outbox.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            after = read_scope(outbox, binding, args.board_url)
            result, receipts = _operation(ledger, outbox, after, args)
    return publish_after_sender(result, runtime.connection, receipts) if receipts is not None else result


def main():
    args = arguments()
    try:
        result = execute(args)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"merge-signal: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result if args.command == "export-log" else {"schema_version": 1, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
