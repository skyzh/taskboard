"""Offline backup primitive for a caller that has stopped serving the board."""

from contextlib import closing, nullcontext
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from taskboard_server.scheduled_work import ownership
from tasks_storage import ScheduleBoard, open_job_ledger, read, stored_table


def save_offline_backup(ledger, destination, *, offline, dump=None):
    """Publish a new private snapshot only after verification.

    The caller must fence legacy SQLite processes that do not use the board
    process lock. A PostgreSQL adapter writes one custom-format archive to the
    provided stream. This helper never chooses a connection from the environment.
    """
    if offline is not True:
        raise ValueError("Stop the board before requesting an offline backup.")
    destination = Path(destination)
    remote = isinstance(ledger, ScheduleBoard)
    if remote and dump is None:
        raise ValueError("Supply a PostgreSQL dump adapter for the offline board.")
    if not remote:
        ledger = ledger.resolve(strict=True)
    guard = nullcontext() if remote else ownership(ledger, "process")
    with guard, NamedTemporaryFile(dir=destination.parent) as output:
        try:
            with closing(open_job_ledger(ledger, write_existing=False)) as db, read(db):
                if not all(stored_table(db, name) for name in ("board_settings", "tasks", "events")):
                    raise ValueError("Uninitialized board.")
                if remote:
                    dump(db, output)
                    output.seek(0)
                    if output.read(5) != b"PGDMP":
                        raise ValueError("Invalid dump format.")
                else:
                    with closing(open_job_ledger(Path(output.name))) as snapshot:
                        db.backup(snapshot)
                        if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                            raise ValueError("Invalid snapshot.")
        except Exception:
            # Driver and process errors can contain connection parameters.
            raise ValueError("Cannot back up the initialized offline board.") from None
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, destination)
    return destination


def save_reserved_snapshot(ledger, destination, *, runtime=None):
    """Fill the operator's private mkstemp file, including fixture and pre-upgrade layouts."""
    from contextlib import ExitStack

    with ExitStack() as stack:
        if runtime is None:
            ledger = ledger.resolve(strict=True)
            stack.enter_context(ownership(ledger, "process"))
            db = stack.enter_context(closing(open_job_ledger(ledger, write_existing=False)))
        else:
            if getattr(runtime, "path", None) != ledger:
                raise ValueError("The backup runtime must own this SQLite ledger.")
            db = stack.enter_context(runtime.connection())
        with closing(open_job_ledger(destination)) as snapshot:
            db.backup(snapshot)
            if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Invalid snapshot.")
