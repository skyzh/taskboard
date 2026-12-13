"""Disposable SQLite ledger for signal and audit tests."""

from argparse import Namespace
import sqlite3

import tasks_core
from tasks_storage import write


def fixture_ledger(case, path):
    db = sqlite3.connect(path)
    case.addCleanup(db.close)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    with write(db):
        tasks_core.ensure_schema(db)
        db.execute(tasks_core.BOARD_SETTINGS_SCHEMA)
    return db


def add_ticket(db, title, owner, step):
    args = Namespace(command="add", title=title, dri=owner, by=owner, brief="", project="T", step=step)
    tasks_core.save_task(db, args, [])


def transition(db, command, number, note, *, by="Avery", review_after=None, **fields):
    args = Namespace(command=command, id=number, note=note, by=by, review_after=review_after,
                     checklist_step=[], start_check=[], check=[], **fields)
    tasks_core.save_task(db, args, [])
