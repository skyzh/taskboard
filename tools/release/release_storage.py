"""Read release facts on the owning process or an exclusively held offline board."""

from contextlib import closing, contextmanager


@contextmanager
def _snapshot(layout):
    from tasks_storage import open_job_ledger, read

    runtime = getattr(layout, "runtime", None)
    if runtime is not None:
        with runtime.connection() as db, read(db):
            yield db
        return
    from taskboard_server.scheduled_work import ownership

    with ownership(layout.database, "process"):
        with closing(open_job_ledger(layout.database, write_existing=False)) as db, read(db):
            yield db


def reporting_state(layout, converted):
    from reporting_hold import reporting_snapshot

    with _snapshot(layout) as db:
        return reporting_snapshot(db, converted)


def deployment_recorded(layout, task_id, source_id, key):
    from tasks_storage import ledger_errors

    try:
        with _snapshot(layout) as db:
            return db.execute(
                "SELECT 1 FROM extension_deliveries WHERE task_id=? AND source_id=? AND observation=?",
                (task_id, source_id, key),
            ).fetchone() is not None
    except (OSError, RuntimeError, *ledger_errors()):
        raise ValueError("Cannot reconcile the deployment receipt.") from None


def identity(db, ledger):
    from tasks_storage import ScheduleBoard, postgres_board_identity

    if isinstance(ledger, ScheduleBoard):
        return postgres_board_identity(db)
    info = ledger.stat()
    return [info.st_dev, info.st_ino]


def _revision(db):
    rows = db.execute("SELECT version_num FROM taskboard_schema_revision").fetchall()
    if len(rows) != 1 or not rows[0][0]:
        raise ValueError("Reconcile the ledger revision under writer exclusion.")
    return rows[0][0]


def schema(layout):
    with _snapshot(layout) as db:
        return identity(db, layout.database), _revision(db)


def before_conversion(layout, hold):
    with _snapshot(layout) as db:
        converted = db.execute("SELECT 1 FROM board_settings WHERE key IN "
                               "('reporting-lines','reporting-lines-before-cutover')").fetchone()
        return (not converted and _revision(db) == hold["revision"]
                and identity(db, layout.database) == hold.get("identity", [hold.get("device"), hold.get("inode")]))


def writer_revision(layout):
    from tasks_storage import open_job_ledger, probe_writer
    from taskboard_server.scheduled_work import ownership
    from contextlib import ExitStack

    with ExitStack() as stack:
        runtime = getattr(layout, "runtime", None)
        if runtime is None:
            stack.enter_context(ownership(layout.database, "process"))
            db = stack.enter_context(closing(open_job_ledger(layout.database)))
        else:
            db = stack.enter_context(runtime.connection())
        with probe_writer(db):
            return _revision(db)


def admitted_schema(database):
    """The file-pinned launcher checks the revision before importing any staged package."""
    import sqlite3
    import fcntl

    info = database.stat()
    lock = database.with_name(database.name + ".process.lock")
    with lock.open("ab") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            return [info.st_dev, info.st_ino], _revision(db)
