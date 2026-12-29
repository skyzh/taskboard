"""Restore a closed synthetic snapshot to the engine under test."""

from contextlib import closing
import sqlite3


def restore(source, target, *, after_copy=None):
    if target.postgres_dsn:
        from tasks_storage_import import import_snapshot
        return import_snapshot(source, target.postgres_dsn)

    # Publish only a completed copy. Keep the source unchanged across upgrade.
    staged = target.scratch / "staged.sqlite3"
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(staged)) as writer:
                reader.backup(writer)
                counts = {
                    name: writer.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                    for name, in writer.execute("SELECT name FROM sqlite_schema WHERE type='table'")
                }
        if after_copy:
            after_copy(counts)
        staged.replace(target.database)
    finally:
        staged.unlink(missing_ok=True)
    target.app(schema_operation="upgrade")
    return counts
