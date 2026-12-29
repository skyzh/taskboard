"""Use a board transaction for an operator outbox, with no secondary file."""

from contextlib import closing, nullcontext
import os
from pathlib import Path

from tasks_notification_log import publish_after_sender
import tasks_storage


def add_storage_options(parser):
    ledger = parser.add_mutually_exclusive_group(required=True)
    ledger.add_argument("--db", type=Path, help="Existing SQLite ledger")
    ledger.add_argument("--postgres", action="store_true", help="Use TASKS_POSTGRES_DSN")
    state = parser.add_mutually_exclusive_group(required=True)
    state.add_argument("--state", type=Path, help="Existing separate SQLite outbox or new path for init")
    state.add_argument("--shared-outbox", action="store_true", help="Keep the outbox in the upgraded board")


def run(args, execute_shared, execute_on):
    if not args.shared_outbox and not args.postgres:
        ledger_path = args.db.expanduser().resolve(strict=True)
        state_path = args.state.expanduser()
        if state_path.exists() and ledger_path.samefile(state_path):
            raise ValueError("Outbox cannot be the task ledger.")
        return execute_on(args, LocalRuntime(ledger_path, args.record_project_log), str(ledger_path))
    if args.postgres and not args.shared_outbox:
        raise ValueError("Use --shared-outbox with --postgres.")
    if args.postgres and not os.environ.get("TASKS_POSTGRES_DSN"):
        raise ValueError("Set TASKS_POSTGRES_DSN for --postgres.")
    read_only = args.command in ("pending", "export-log") and not args.record_project_log
    try:
        with closing(tasks_storage.operator_ledger(args.db, write_existing=not read_only)) as db:
            return execute_shared(db, args)
    except ValueError:
        raise
    except Exception:
        raise ValueError("Could not use the board outbox. Check the connection and migration status.") from None


def operate(db, args, dispatch):
    if db.in_transaction:
        raise ValueError("An outbox operation requires an idle connection.")
    transaction = tasks_storage.read if args.command in ("pending", "export-log") else tasks_storage.write
    with transaction(db):
        result, receipts = dispatch(db, args)
    if receipts is not None:
        return publish_after_sender(result, lambda: nullcontext(db), receipts)
    return result


def through_event(db):
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


class LocalRuntime:
    """Read the existing board, opening it for writes only for explicit publication."""

    def __init__(self, path, publish):
        self.path = path
        self.publish = publish

    def connection(self):
        return closing(tasks_storage.open_sqlite(self.path, write_existing=self.publish))
