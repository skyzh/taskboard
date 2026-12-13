"""Seed the pre-service ticket using the fixture server's Python environment."""

from argparse import Namespace
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.checkout import add_packages

add_packages("client", "cli", "server")

from tasks_core import create_task_record, ensure_schema
from tasks_storage import write


if __name__ == "__main__":
    database, title, step = sys.argv[1:]
    with closing(sqlite3.connect(database)) as db, write(db):
        db.row_factory = sqlite3.Row
        ensure_schema(db)
        create_task_record(db, Namespace(title=title, step=step, project="T", brief="", dri="Avery", by="Avery"), [])
