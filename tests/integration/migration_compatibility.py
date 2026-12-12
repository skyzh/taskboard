"""Shared rollback checks for disposable SQLite and PostgreSQL ledgers."""

from sqlalchemy import text

from taskboard_server.migrate import migrate, migration
from tasks_storage import SCHEMA_REVISION_TABLE


def stamp(connection, revision):
    connection.execute(text(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = :rev"), {"rev": revision})


def _snapshot(engine, table):
    # Read raw DDL independently of the migration validator, including wrong uniqueness.
    query = (
        "SELECT name, sql FROM sqlite_schema WHERE type = 'index' AND tbl_name = :table"
        if engine.dialect.name == "sqlite"
        else "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema() AND tablename = :table"
    )
    with engine.connect() as connection:
        revision = connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar_one()
        return revision, dict(connection.execute(text(query), {"table": table}).all())


def check_index(test, restart, engine, name, wrong_sql, *, table="events", previous=None, before_prepare=False):
    """Reject missing and malformed indexes before repair, then replay the original receipt."""
    revision, indexes = _snapshot(engine, table)
    original = indexes[name]
    error = f"requires the exact {name} index"
    for sql in (None, *wrong_sql):
        with engine.begin() as connection:
            connection.exec_driver_sql(f"DROP INDEX {name}")
            if sql:
                connection.exec_driver_sql(sql)
        if sql and previous:
            with engine.begin() as connection:
                stamp(connection, previous["recorded_revision"])
            before = _snapshot(engine, table)
            with test.assertRaisesRegex(ValueError, error):
                restart(schema_operation="upgrade")
            test.assertEqual(_snapshot(engine, table), before)
            test.assertEqual(migrate(engine), previous)
            with engine.begin() as connection:
                stamp(connection, revision)

        broken = _snapshot(engine, table)
        test.assertEqual(name in broken[1], bool(sql))
        if before_prepare:
            # A transaction rollback could otherwise conceal a legacy repair attempt.
            def unexpected_prepare(_):
                test.fail(f"Startup reached schema preparation with invalid {name}")

            with test.assertRaisesRegex(ValueError, error):
                with migration(engine, apply=True, prepare=unexpected_prepare):
                    test.fail("Invalid index accepted")
            test.assertEqual(_snapshot(engine, table), broken)
        for policy in ("auto", "validate-only"):
            with test.assertRaisesRegex(ValueError, error):
                restart(schema_startup=policy)
            test.assertEqual(_snapshot(engine, table), broken)
        for apply in (False, True):
            with test.assertRaisesRegex(ValueError, error):
                migrate(engine, apply=apply)
            test.assertEqual(_snapshot(engine, table), broken)
        with engine.begin() as connection:
            if sql:
                connection.exec_driver_sql(f"DROP INDEX {name}")
            connection.exec_driver_sql(original)
    for policy in ("auto", "validate-only"):
        restart(schema_startup=policy)
        test.assertEqual(_snapshot(engine, table), (revision, indexes))
