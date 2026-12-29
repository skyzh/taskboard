"""Opt-in login storage. The serving process never creates or imports a database."""

from argparse import ArgumentParser
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat
from threading import Lock

from raft_sessions import DurableSessions, PrivateSessionStore
import tasks_storage


FILE = "TASKS_PRIVATE_SESSION_DB"
DSN = "TASKS_PRIVATE_SESSION_DSN"
PROVIDERS = {
    "raft": "raft-sessions.sqlite3",
    "human": "raft-human-day-sessions.sqlite3",
    "marketplace": "raft-marketplace-sessions.sqlite3",
    "oidc": "oidc-sessions.sqlite3",
}


@contextmanager
def private_store(environment, *, preflight=False):
    path, dsn = environment.get(FILE), environment.get(DSN)
    if bool(path) == bool(dsn):
        raise ValueError(f"Select exactly one of {FILE} and {DSN}.")
    if dsn:
        if preflight:
            yield PrivateSessionStore(lambda: closing(tasks_storage.Postgres(dsn)))
            return
        from taskboard_server.postgres_runtime import PostgresRuntime

        with closing(PostgresRuntime(dsn)) as runtime:
            runtime.attempt(lambda _: None)
            yield PrivateSessionStore(lambda: closing(runtime.acquire()))
        return

    location = Path(path)
    if not location.is_absolute():
        raise ValueError("Use an absolute private database path.")
    DurableSessions._check_private(location.parent, stat.S_ISDIR, 0o700)
    DurableSessions._check_private(location, stat.S_ISREG, 0o600)
    # A single private handle is shared across the SQLite host's HTTP threads.
    lock = Lock()
    with closing(sqlite3.connect(location.as_uri() + "?mode=rw", uri=True, check_same_thread=False)) as db:
        @contextmanager
        def connection():
            with lock:
                yield db

        yield PrivateSessionStore(connection)


def configure(shutdown, environment, raft, oidc, *, marketplace, database, postgres_dsn, retained, forked=False):
    if FILE not in environment and DSN not in environment:
        return
    provider = oidc if oidc is not None else raft
    if retained or provider is None or bool(environment.get(DSN)) != bool(postgres_dsn):
        raise ValueError("Choose a private store matching the login service and board engine.")
    if ((postgres_dsn and environment.get(DSN) == postgres_dsn)
            or (database and environment.get(FILE) and Path(database).resolve() == Path(environment[FILE]).resolve())):
        raise ValueError("Keep private sessions separate from the board.")
    kinds = ["oidc" if oidc is not None else "marketplace" if marketplace else "raft"]
    if provider.get("human_session_installation_id"):
        kinds.append("human")
    directory = provider.get("session_dir")
    sources = [Path(directory) / PROVIDERS[kind] for kind in kinds] if directory else []
    if not forked:
        store = shutdown.enter_context(private_store(environment))
        validate(store, sources)
        provider["session_dir"] = store
        return

    # Login constructors prune expired sessions while building the app. Close
    # every preflight connection before Gunicorn forks, including SQLite.
    @contextmanager
    def preflight():
        with private_store(environment, preflight=True) as temporary, temporary.connection() as db:
            yield db

    store = PrivateSessionStore(preflight)
    validate(store, sources)
    provider["session_dir"] = store

    @contextmanager
    def worker():
        with private_store(environment) as local:
            validate(local, sources)
            store.connection = local.connection
            yield

    return worker


def validate(store, sources):
    with store.connection() as db, tasks_storage.read(db):
        if (any(tasks_storage.has_table(db, table) for table in ("tasks", "board_settings", "sessions"))
                or not all(tasks_storage.has_table(db, table) for table in
                           ("private_sessions", "session_imports", "taskboard_writer"))):
            raise ValueError("Initialize a dedicated private session database offline.")
        for source in sources:
            if source.exists() and not db.execute(
                "SELECT 1 FROM session_imports WHERE source = ? AND location = ?", (source.name, str(source)),
            ).fetchone():
                raise ValueError("Import the existing login sessions before switching stores.")


def main():
    parser = ArgumentParser(description="Prepare a separate session database while login services are stopped.")
    parser.add_argument("--import-provider", choices=PROVIDERS)
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    if bool(args.import_provider) != bool(args.directory):
        parser.error("Supply both --import-provider and --directory for a legacy import.")
    with private_store(os.environ) as store:
        store.initialize()
        if args.import_provider:
            count = store.import_legacy(args.directory, marketplace=args.import_provider == "marketplace",
                                        filename=PROVIDERS[args.import_provider])
            print(f"Imported {count} sessions.")


if __name__ == "__main__":
    main()
