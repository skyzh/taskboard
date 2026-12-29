"""Isolated storage for tests that construct their own schema."""

import sqlite3

from postgres_fixture import disposable_schema
from tasks_storage import Postgres


def empty_database(case, *, foreign_keys=True):
    if getattr(case, "postgres_dsn", None):
        db = Postgres(disposable_schema(case.postgres_dsn, case.addCleanup))
        case.addCleanup(db.close)
        # Shared write transactions lock this singleton before changing the ledger.
        db.execute("CREATE TABLE taskboard_writer (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO taskboard_writer VALUES (1)")
    else:
        db = sqlite3.connect(":memory:")
        case.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        if foreign_keys:
            db.execute("PRAGMA foreign_keys = ON")
    return db


def prepared_postgres(case, url=None):
    from tasks_service import prepare_postgres

    dsn = disposable_schema(case.postgres_dsn, case.addCleanup)
    prepare_postgres(dsn, url, None, initial_project=("T", "Fixture tasks"))
    db = Postgres(dsn)
    case.addCleanup(db.close)
    return dsn, db


def snapshot(db):
    """Compare all ledger rows across a refused operation."""
    if not isinstance(db, Postgres):
        return db.serialize()
    tables = db.execute("SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = current_schema()")
    return {name: sorted(row[0] for row in db.execute(f"SELECT row_to_json(t)::text FROM {name} t"))
            for name, in tables}
