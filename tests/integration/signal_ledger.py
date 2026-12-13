"""Disposable SQLite ledger for signal and audit tests."""

from argparse import Namespace
import sqlite3

import tasks_core
from taskboard_server.migrations.settings import CREATE_SETTINGS
from tasks_service import prepare
from tasks_storage import write


def fixture_ledger(case, path, *, historical=False):
    if not historical:
        prepare(path, None, None, initial_project=("T", "Taskboard"))
    db = sqlite3.connect(path)
    case.addCleanup(db.close)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if historical:
        # These tests install predecessor tables before the first service upgrade.
        with write(db):
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'board_settings'").fetchone():
                db.execute(CREATE_SETTINGS)
            tasks_core.ensure_schema(db)
    return db


def add_ticket(db, title, owner, step):
    args = Namespace(command="add", title=title, dri=owner, by=owner, brief="", project="T", step=step)
    tasks_core.save_task(db, args, [])


def transition(db, command, number, note, *, by="Avery", review_after=None, **fields):
    args = Namespace(command=command, id=number, note=note, by=by, review_after=review_after,
                     checklist_step=[], start_check=[], check=[], **fields)
    tasks_core.save_task(db, args, [])
