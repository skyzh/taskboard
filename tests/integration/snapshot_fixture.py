"""Restore a closed synthetic snapshot to the engine under test."""

from contextlib import closing
from pathlib import Path
import sqlite3

from alembic.script import ScriptDirectory
from taskboard_server import migrate
from tasks_storage import SCHEMA_REVISION_TABLE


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
    # Explicit upgrades can intentionally stop at a retained revision. Exercise
    # every step to the checkout head and reject stalled or cyclic upgrades.
    scripts = Path(migrate.__file__).with_name("migrations")
    config = migrate.migration_config(None, scripts, SCHEMA_REVISION_TABLE)
    head = ScriptDirectory.from_config(config).get_current_head()
    seen = set()
    while True:
        target.app(schema_operation="upgrade")
        with closing(target.connect()) as db:
            revision, = db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchall()
        if revision[0] == head:
            break
        if revision[0] in seen:
            raise AssertionError(f"Snapshot upgrade stalled at {revision[0]} before {head}")
        seen.add(revision[0])
    return counts
