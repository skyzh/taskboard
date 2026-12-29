"""Exercise the supported Taskboard migration against populated ledgers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
import unittest
from unittest.mock import patch

from alembic import command
from alembic.util import CommandError
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.pool import NullPool

import legacy_creates
import test_tasks_service as fixture
import tasks_service
from migration_compatibility import check_index, stamp
from taskboard_server import external_agents, migrate as migrations, startup_schema
from taskboard_server.migrate import (
    AGENT_API_USAGE, EVENTS_ACTION, EVENTS_TASK_CURRENT, PROFILE_BASELINE, RELATIONSHIP_KINDS,
    BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, REFERENCE_LOOKUP, WAKE_AUDIT, DROP_CREATE_RECEIPTS, EVENTS_TASK, REPORT_INDEXES, REVIEW_RECIPIENT, WATCHED_FYI, migrate, migrate_extension,
)
from taskboard_server.migrations import checklist, notification_preferences, rollout_storage, worker_runs
from tasks_storage import SCHEMA_REVISION_TABLE, open_sqlite


def replay_settings_bootstrap(test, engine, prepare):
    def snapshot():
        with engine.connect() as connection:
            tables = sorted(inspect(connection).get_table_names())
            return (tables, connection.exec_driver_sql(
                f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}"
            ).all(), connection.exec_driver_sql("SELECT key, value FROM board_settings ORDER BY key").all())

    def stop(*args, **kwargs):
        raise RuntimeError("injected failure")

    with patch.object(tasks_service.projects, "bootstrap", stop), test.assertRaisesRegex(RuntimeError, "injected"):
        prepare()
    test.assertEqual(inspect(engine).get_table_names(), [])
    with test.assertRaisesRegex(RuntimeError, "injected"):
        prepare(finish=stop)
    test.assertEqual(inspect(engine).get_table_names(), [])

    prepare()
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO board_settings VALUES ('custom', 'keep')")
    original = snapshot()
    test.assertEqual(dict(original[2])["default_project"], "Z")
    prepare()
    test.assertEqual(snapshot(), original)
    with test.assertRaisesRegex(ValueError, "another Raft Server"):
        prepare(server="other")
    test.assertEqual(snapshot(), original)
    with test.assertRaisesRegex(RuntimeError, "injected"):
        prepare(finish=stop)
    test.assertEqual(snapshot(), original)

    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE board_settings RENAME TO saved_settings")
    for layout in (None, "key TEXT, value TEXT NOT NULL", "key TEXT PRIMARY KEY, value TEXT",
                   "key TEXT PRIMARY KEY, value INTEGER NOT NULL"):
        with test.subTest(layout=layout):
            if layout:
                with engine.begin() as connection:
                    connection.exec_driver_sql(f"CREATE TABLE board_settings ({layout})")
            with test.assertRaisesRegex(ValueError, "board_settings"):
                prepare()
            test.assertEqual(inspect(engine).has_table("board_settings"), bool(layout))
            if layout:
                with engine.begin() as connection:
                    connection.exec_driver_sql("DROP TABLE board_settings")
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE saved_settings RENAME TO board_settings")
    prepare()
    test.assertEqual(snapshot(), original)


def check_reference_keys(test, engine, restart, operator):
    postgres = engine.dialect.name == "postgresql"

    def snapshot():
        with engine.connect() as connection:
            catalog = """
                SELECT indexname, indexdef FROM pg_indexes
                WHERE schemaname = current_schema() AND tablename = 'task_references'
                UNION ALL
                SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                WHERE conrelid = 'task_references'::regclass ORDER BY 1, 2
            """ if postgres else """
                SELECT name, sql FROM sqlite_schema WHERE tbl_name = 'task_references' ORDER BY name
            """
            return (
                connection.exec_driver_sql(catalog).all(),
                connection.exec_driver_sql("SELECT * FROM task_references ORDER BY task_id, url").all(),
                connection.exec_driver_sql("SELECT * FROM task_link_exclusions ORDER BY task_id, kind, target").all(),
                connection.exec_driver_sql("SELECT * FROM events ORDER BY id").all(),
                connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
            )

    def refused():
        before = snapshot()
        for policy in ("validate-only", "auto"):
            with test.assertRaisesRegex(ValueError, "task_references.*url.*label"):
                restart(schema_startup=policy)
            test.assertEqual(snapshot(), before)
        for action in ("check", "upgrade"):
            operator(action, ready=False)
            test.assertEqual(snapshot(), before)

    @contextmanager
    def reference_index(definition):
        with engine.begin() as connection:
            connection.exec_driver_sql(f"CREATE UNIQUE INDEX custom_reference ON task_references {definition}")
        try:
            yield
        finally:
            with engine.begin() as connection:
                connection.exec_driver_sql("DROP INDEX custom_reference")

    conflicts = ["(url, label)", "(label, url)", "(label DESC, url)"]
    controls = ["(url, label, task_id)", "(url, lower(label))", "(url, label) WHERE icon IS NOT NULL"]
    if postgres:
        conflicts.append("(url, label) INCLUDE (icon)")
        controls.append("(task_id, url) INCLUDE (label)")
    for key in conflicts:
        with test.subTest(conflicting_key=key), reference_index(key):
            refused()
    for key in controls:
        with test.subTest(allowed_key=key), reference_index(key):
            operator("check")

    # SQLite creates an implicit index for a table constraint and cannot add it in place.
    with engine.begin() as connection:
        if postgres:
            connection.exec_driver_sql(
                "ALTER TABLE task_references ADD CONSTRAINT shared_link UNIQUE (label, url) DEFERRABLE"
            )
        else:
            connection.exec_driver_sql("ALTER TABLE task_references RENAME TO original_references")
            connection.exec_driver_sql("""
                CREATE TABLE task_references (
                    task_id INTEGER NOT NULL REFERENCES tasks(id), url TEXT NOT NULL,
                    label TEXT NOT NULL, icon TEXT, PRIMARY KEY (task_id, url), UNIQUE (label, url)
                )
            """)
            connection.exec_driver_sql("INSERT INTO task_references SELECT * FROM original_references")
    with test.subTest(reversed_constraint=True):
        refused()
    with engine.begin() as connection:
        if postgres:
            connection.exec_driver_sql("ALTER TABLE task_references DROP CONSTRAINT shared_link")
        else:
            connection.exec_driver_sql("DROP TABLE task_references")
            connection.exec_driver_sql("ALTER TABLE original_references RENAME TO task_references")
    operator("upgrade")
    operator("check")


def check_retained_lookup(test, board, engine, restart, operator):
    def state():
        with engine.connect() as db:
            return (
                db.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                db.exec_driver_sql("SELECT * FROM task_references ORDER BY task_id, url").all(),
                db.exec_driver_sql("SELECT * FROM events ORDER BY id").all(),
                sorted(i["name"] for i in inspect(db).get_indexes("task_references")),
            )

    # Exercise the handoff with populated records and an independent extension.
    proof = Path(migrations.__file__).with_name("release_proof_migrations")
    with engine.begin() as db:
        stamp(db, migrations.RELEASE_WATCHES)
        db.exec_driver_sql("DROP INDEX task_references_url")
        db.exec_driver_sql("DROP INDEX IF EXISTS audit_events_wake")
    migrate_extension(engine, "release_proof", proof, apply=True)
    previous = state()
    restart(schema_startup="validate-only")
    operator("check")
    test.assertEqual(state(), previous)
    with engine.begin() as db:
        db.exec_driver_sql("CREATE INDEX task_references_url ON task_references (task_id, url)")
    conflict = state()
    operator("upgrade", ready=False)
    test.assertEqual(state(), conflict)
    with engine.begin() as db:
        db.exec_driver_sql("DROP INDEX task_references_url")
    with test.assertRaisesRegex(RuntimeError, "abort lookup"):
        with migrations.migration(engine, apply=True, explicit_upgrade=True) as (db, report):
            test.assertEqual(report["applied_revision"], REFERENCE_LOOKUP)
            migrations.require_reference_lookup(db)
            raise RuntimeError("abort lookup")
    test.assertEqual(state(), previous)
    operator("upgrade")
    installed = state()
    test.assertEqual(installed[0], REFERENCE_LOOKUP)
    test.assertEqual(installed[1:3], previous[1:3])
    test.assertIn("task_references_url", installed[3])
    with engine.begin() as db:
        test.assertEqual(db.exec_driver_sql("SELECT version_num FROM taskboard_ext_release_proof_rev").scalar(),
                         "0001_watch_proof")
        test.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM github_release_proofs").scalar(), 0)
        db.exec_driver_sql("DROP INDEX task_references_url")
    # Neither quoted names nor storage options describe the indexed keys.
    name = '"audit USING btree (url, task_id) USING key"'
    invalid = [None, "(task_id, url)", "(url, task_id) WHERE icon IS NULL", "(url DESC, task_id)"]
    valid = ["(url, task_id)"]
    if engine.dialect.name == "postgresql":
        invalid.extend(['(url COLLATE "C", task_id)', "(url text_pattern_ops, task_id)", "(url) INCLUDE (task_id)"])
        valid.extend(["(url, task_id) WITH (fillfactor=80)", "(url, task_id) INCLUDE (icon)"])
    else:
        invalid.append("(url COLLATE NOCASE, task_id)")
        valid.append("(url COLLATE binary, task_id)")
    for definition in invalid:
        with test.subTest(definition=definition):
            if definition:
                with engine.begin() as db:
                    db.exec_driver_sql(f"CREATE INDEX {name} ON task_references {definition}")
            before = state()
            for policy in ("validate-only", "auto"):
                with test.assertRaisesRegex(ValueError, "full nonunique"):
                    restart(schema_startup=policy)
            operator("upgrade", ready=False)
            test.assertEqual(state(), before)
        if definition:
            with engine.begin() as db:
                db.exec_driver_sql(f"DROP INDEX {name}")

    for definition in valid:
        with engine.begin() as db:
            db.exec_driver_sql(f"CREATE INDEX adopted_lookup ON task_references {definition}")
            stamp(db, migrations.RELEASE_WATCHES)
        operator("upgrade")
        test.assertEqual(state()[3], ["adopted_lookup"])
        with test.subTest(definition=definition):
            before = state()
            operator("check")
            restart(schema_startup="validate-only")
            test.assertEqual(state(), before)
        if definition != valid[-1]:
            with engine.begin() as db:
                db.exec_driver_sql("DROP INDEX adopted_lookup")
    # Validation must leave an explicit intermediate upgrade on 0021.
    test.assertEqual(before[0], REFERENCE_LOOKUP)
    restart(schema_startup="validate-only")
    with engine.begin() as db:
        test.assertNotIn("audit_events_wake", {i["name"] for i in inspect(db).get_indexes("audit_events")})
        for operation in ("accept-app-wake", "recover-signed-work"):
            db.execute(text("INSERT INTO audit_events (scope, actor, operation, record_type, record_id, at) "
                            "VALUES ('private', 'Avery', :operation, 'app-wake:board', '1', '2026-01-01')"),
                       {"operation": operation})
        history = db.exec_driver_sql("SELECT * FROM audit_events ORDER BY id").all()
        db.exec_driver_sql("CREATE INDEX audit_events_wake ON audit_events (actor)")
    operator("upgrade", ready=False)
    test.assertEqual(state(), before)
    with engine.begin() as db:
        db.exec_driver_sql("DROP INDEX audit_events_wake")
    with test.assertRaisesRegex(RuntimeError, "abort wake"):
        with migrations.migration(engine, apply=True, explicit_upgrade=True) as (db, report):
            test.assertEqual(report["applied_revision"], WAKE_AUDIT)
            migrations.require_wake_audit(db)
            raise RuntimeError("abort wake")
    test.assertEqual(state(), before)
    with engine.connect() as db:
        test.assertNotIn("audit_events_wake", {i["name"] for i in inspect(db).get_indexes("audit_events")})
    operator("upgrade")
    restart(schema_startup="validate-only")
    test.assertEqual(state()[0], WAKE_AUDIT)
    operator("upgrade")
    test.assertEqual(state()[0], migrations.RELEASE_LOOKUP)
    operator("upgrade")
    test.assertEqual(state()[0], migrations.REQUEST_TAGS)
    operator("upgrade")
    test.assertEqual(state()[0], migrations.TICKET_CREATES)
    operator("upgrade")
    test.assertEqual(state()[0], migrations.SUMMARY_OWNER)
    operator("upgrade")
    test.assertEqual(state()[0], migrations.REQUESTER_REVIEWS)
    operator("upgrade")
    with engine.connect() as db:
        migrations.require_release_lookup(db)
        migrations.require_wake_audit(db)
        test.assertEqual(db.exec_driver_sql("SELECT * FROM audit_events ORDER BY id").all(), history)
    test.assertEqual(state()[1:], before[1:])
    owner, _ = board.login(restart(schema_startup="validate-only"), "Avery")
    board.action(owner, "link-reference", {"id": "T-2", "url": "https://example.test/after", "label": "Later"})
    written = state()
    restart()
    test.assertEqual(state(), written)
    test.assertEqual(written[0], DROP_CREATE_RECEIPTS)
    test.assertEqual(len(written[1]), len(before[1]) + 1)


def replay_validate_only_startup(test, board, restart, engine, *, postgres_dsn=None):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Keep the existing ticket through explicit preparation"
    board.action(owner, "create-task", {"title": title, "step": "Verify the upgrade."})
    source_url = "https://example.test/migration/source"
    board.action(owner, "link-reference", {"id": "T-1", "url": source_url, "label": "Original reference"})
    exclusion = (1, "github", "example/course#7")
    config = board.database.with_name("startup-policy.toml")
    config.write_text('''\
[initial_project]
prefix = "T"
title = "Taskboard"

[schema]
startup = "validate-only"
''', encoding="utf-8")
    env = {
        "TASKS_PUBLIC_URL": fixture.ORIGIN + fixture.BASE,
        "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE,
        "TASKS_RAFT_SERVER_ID": fixture.SERVER,
        "TASKS_RAFT_CLIENT_ID": fixture.CLIENT,
        "TASKS_RAFT_CLIENT_SECRET": "synthetic-fixture-only",
        "TASKS_TEAM_DRI_PROJECT": "T",
    }

    def operator(operation, *, ready=True, dsn=postgres_dsn):
        ledger = ["--postgres"] if dsn else ["--db", str(board.database)]
        settings = {**env, "TASKS_POSTGRES_DSN": dsn} if dsn else env
        errors = StringIO()
        with patch.dict(os.environ, settings, clear=True), redirect_stdout(StringIO()), redirect_stderr(errors):
            args = [*ledger, "--config", str(config), operation]
            if ready:
                test.assertEqual(migrations.main(args), 0, errors.getvalue())
            else:
                with test.assertRaises(SystemExit) as failed:
                    migrations.main(args)
                test.assertEqual(failed.exception.code, 1, errors.getvalue())

    def snapshot():
        with engine.connect() as connection:
            catalog = inspect(connection)
            return {
                "tables": sorted(catalog.get_table_names()),
                "profile_columns": [
                    (column["name"], str(column["type"]), column["nullable"], column["default"], column.get("computed"))
                    for column in catalog.get_columns("board_principals")
                ],
                "revision": connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                "settings": connection.exec_driver_sql("SELECT key, value FROM board_settings ORDER BY key").all(),
            }

    def assert_rejected_without_changes():
        before = snapshot()
        with test.assertRaises(ValueError):
            restart(schema_startup="validate-only")
        operator("check", ready=False)
        test.assertEqual(snapshot(), before)

    # The default T still exists, but the ticket points outside the registry.
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE tasks SET project_prefix = 'LAB' WHERE id = 1")
    with test.assertRaisesRegex(ValueError, "Unknown ticket project"):
        restart(schema_startup="validate-only")
    operator("check", ready=False)
    with engine.begin() as connection:
        test.assertEqual(connection.exec_driver_sql("SELECT project_prefix FROM tasks WHERE id = 1").scalar(), "LAB")
        connection.exec_driver_sql("UPDATE tasks SET project_prefix = 'T' WHERE id = 1")
    operator("check")

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE external_agent_enrollments")
        connection.exec_driver_sql(external_agents.SCHEMA.replace(
            "principal TEXT NOT NULL UNIQUE", "principal TEXT NOT NULL",
        ))
    assert_rejected_without_changes()
    operator("upgrade", ready=False)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE external_agent_enrollments")
    operator("upgrade")

    for table in ("external_agent_enrollments", "goal_review_receipts"):
        with test.subTest(missing=table):
            with engine.begin() as connection:
                connection.exec_driver_sql(f"DROP TABLE {table}")
            assert_rejected_without_changes()
            operator("upgrade")
            test.assertTrue(inspect(engine).has_table(table))

    for table in ("task_link_exclusions", "task_references"):
        with test.subTest(missing=table):
            with engine.begin() as connection:
                connection.exec_driver_sql(f"ALTER TABLE {table} RENAME TO saved_table")
            before = snapshot()
            assert_rejected_without_changes()
            operator("upgrade", ready=False)
            test.assertEqual(snapshot(), before)
            with engine.begin() as connection:
                connection.exec_driver_sql(f"ALTER TABLE saved_table RENAME TO {table}")

    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO task_link_exclusions VALUES (1, 'github', 'example/course#7')")
    check_reference_keys(test, engine, restart, operator)

    # Model an older native ledger, with a real persisted reference and no icon column.
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE task_references DROP COLUMN icon")

    def reference_state(connection):
        return (
            {column["name"] for column in inspect(connection).get_columns("task_references")},
            connection.exec_driver_sql("SELECT task_id, url, label FROM task_references").all(),
            connection.exec_driver_sql("SELECT task_id, kind, target FROM task_link_exclusions").all(),
        )

    with engine.connect() as connection:
        previous = reference_state(connection)
        test.assertNotIn("icon", previous[0])
        test.assertEqual(previous[1:], ([(1, source_url, "Original reference")], [exclusion]))
        if postgres_dsn:
            test.assertEqual(connection.exec_driver_sql("SELECT schema_version FROM taskboard_writer").scalar(), 1)

    with test.assertRaisesRegex(ValueError, r"missing task_references\.icon"):
        restart(schema_startup="validate-only")
    operator("check", ready=False)

    def fail_after_preparation(connection, required, **bindings):
        test.assertEqual(reference_state(connection), (previous[0] | {"icon"}, *previous[1:]))
        startup_schema_validate(connection, required, **bindings)
        raise ValueError("Fictional failure before committing the configured upgrade")

    startup_schema_validate = startup_schema.validate_connection
    with patch.object(startup_schema, "validate_connection", side_effect=fail_after_preparation) as verify:
        operator("upgrade", ready=False)
    verify.assert_called_once()
    with engine.connect() as connection:
        test.assertEqual(reference_state(connection), previous)

    operator("upgrade")
    with engine.connect() as connection:
        test.assertEqual(reference_state(connection), (previous[0] | {"icon"}, *previous[1:]))
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE task_references DROP COLUMN icon")
    restart()
    with engine.connect() as connection:
        test.assertEqual(reference_state(connection), (previous[0] | {"icon"}, *previous[1:]))

    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE review_clock_handoffs RENAME COLUMN request_digest TO old_digest")
        connection.exec_driver_sql("DROP TABLE external_agent_enrollments")
    before = snapshot()
    operator("upgrade", ready=False)
    test.assertEqual(snapshot(), before)
    test.assertFalse(inspect(engine).has_table("external_agent_enrollments"))
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE review_clock_handoffs RENAME COLUMN old_digest TO request_digest")
    operator("upgrade")

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE watched_fyi_receipts")
        connection.exec_driver_sql("DROP TABLE watched_fyi_preferences")
        connection.exec_driver_sql(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}'")
    assert_rejected_without_changes()
    operator("upgrade")

    prepared = snapshot()
    test.assertEqual(prepared["revision"], DROP_CREATE_RECEIPTS)
    operator("upgrade")
    test.assertEqual(snapshot(), prepared)

    if postgres_dsn:
        read_only_dsn = postgres_dsn + "%20-cdefault_transaction_read_only%3Don"
        restart(schema_startup="validate-only", dsn=read_only_dsn)
        operator("check", dsn=read_only_dsn)
    else:
        with closing(open_sqlite(board.database)) as incumbent:
            incumbent.execute("BEGIN IMMEDIATE")
            restart(schema_startup="validate-only")
            operator("check")
    test.assertEqual(snapshot(), prepared)

    owner, signed_id = board.login(restart(schema_startup="validate-only"), "Avery")
    task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
    test.assertEqual((task["title"], task["dri"], signed_id), (title, owner_id, owner_id))
    board.action(owner, "link-reference", {"id": "T-1", "url": source_url, "label": "Original reference", "icon": "slack"})
    sources = board.action(owner, "task", query_string={"id": "T-1"})["sources"]
    test.assertTrue(any(source["url"] == source_url and source["icon"] == "slack" for source in sources))

    board.action(owner, "create-task", {"title": "Reuse the reference", "step": "Check the shared URL."})
    board.action(owner, "link-reference", {"id": "T-2", "url": source_url, "label": "Original reference", "icon": "github"})
    for ticket, icon in (("T-1", "slack"), ("T-2", "github")):
        links = board.action(owner, "task", query_string={"id": ticket})["sources"]
        test.assertIn((source_url, "Original reference", icon), [(x["url"], x["label"], x["icon"]) for x in links])

    check_retained_lookup(test, board, engine, restart, operator)

    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE board_principals DROP COLUMN role")
        connection.exec_driver_sql("ALTER TABLE board_principals ADD COLUMN role INTEGER")
    assert_rejected_without_changes()


def replay_versioned_profiles(test, board, app, restart, engine):
    owner, owner_id = board.login(app, "Avery")
    board.action(owner, "set-profile", {"role": "Fixture release tester"})
    board.action(owner, "create-task", {"title": "Keep the existing ticket", "step": "Verify the upgrade."})
    test.assertEqual(migrate(engine)["recorded_revision"], DROP_CREATE_RECEIPTS)

    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        connection.exec_driver_sql("DROP TABLE watched_fyi_receipts")
        connection.exec_driver_sql("DROP TABLE watched_fyi_preferences")
        connection.exec_driver_sql("DROP TABLE agent_api_usage")
        connection.exec_driver_sql("DROP TABLE recurring_review_runs")
        connection.exec_driver_sql("DROP TABLE recurring_review_tickets")
        connection.exec_driver_sql("ALTER TABLE board_principals DROP COLUMN short_role")
        connection.exec_driver_sql("DROP INDEX events_task_current")
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    upgrade = command.upgrade

    def interrupt_startup(config, revision):
        upgrade(config, revision)
        raise RuntimeError("Fictional startup migration failure")

    with patch.object(command, "upgrade", side_effect=interrupt_startup):
        with test.assertRaisesRegex(RuntimeError, "Fictional startup migration failure"):
            restart()
    test.assertFalse(inspect(engine).has_table(SCHEMA_REVISION_TABLE))
    test.assertNotIn("events_task_current", {index["name"] for index in inspect(engine).get_indexes("events")})
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    def interrupt_version_write(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith(f"UPDATE {SCHEMA_REVISION_TABLE}"):
            raise RuntimeError("Fictional version-write failure")

    event.listen(engine, "before_cursor_execute", interrupt_version_write)
    try:
        with test.assertRaisesRegex(RuntimeError, "Fictional version-write failure"):
            migrate(engine, apply=True)
    finally:
        event.remove(engine, "before_cursor_execute", interrupt_version_write)

    test.assertFalse(inspect(engine).has_table(SCHEMA_REVISION_TABLE))
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    owner, signed_id = board.login(restart(), "Avery")
    test.assertEqual(migrate(engine, apply=True)["recorded_revision"], DROP_CREATE_RECEIPTS)
    profile = board.call(owner, "/api/v1/session").json["actor"]
    task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
    test.assertEqual((signed_id, profile["role"]), (owner_id, "Fixture release tester"))
    test.assertEqual((task["title"], task["dri"]), ("Keep the existing ticket", owner_id))


def replay_additive_rollback(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    test.assertEqual(migrate(engine)["recorded_revision"], DROP_CREATE_RECEIPTS)
    board.action(owner, "create-task", {"title": "Read after rollback", "step": "Review the signed write."})
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO agent_api_usage VALUES ('2026-11-26', 'Avery', 'GET task', 'T', 1, 1)")
    owner, signed_id = board.login(restart(), "Avery")
    task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
    test.assertEqual((task["title"], task["dri"], signed_id), ("Read after rollback", owner_id, owner_id))
    with engine.begin() as connection:
        test.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                         DROP_CREATE_RECEIPTS)
        test.assertEqual(connection.exec_driver_sql("SELECT calls FROM agent_api_usage").scalar(), 1)
        connection.exec_driver_sql("ALTER TABLE agent_api_usage DROP COLUMN calls")
        connection.exec_driver_sql("ALTER TABLE agent_api_usage ADD COLUMN "
                                   "calls BIGINT GENERATED ALWAYS AS (1) " +
                                   ("VIRTUAL" if connection.dialect.name == "sqlite" else "STORED") + " NOT NULL")
    with test.assertRaisesRegex(ValueError, "request usage table has an unsupported layout"):
        restart()


def replay_events_index_migration(test, board, restart, engine):
    app = restart()
    owner, owner_id = board.login(app, "Avery")
    title = "Preserve the existing ticket across the index migration"
    board.action(owner, "create-task", {"title": title, "step": "Check the migration receipt."})

    def index_exists():
        return "events_task_current" in {index["name"] for index in inspect(engine).get_indexes("events")}

    with engine.begin() as connection:
        stamp(connection, WATCHED_FYI)
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")
    report = migrate(engine, apply=True)
    test.assertEqual((report["recorded_revision"], report["applied_revision"]), (WATCHED_FYI, DROP_CREATE_RECEIPTS))

    for policy in ("auto", "validate-only"):
        app = restart(schema_startup=policy)
        owner, signed_id = board.login(app, "Avery")
        task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((task["title"], task["dri"], signed_id), (title, owner_id, owner_id))

    test.assertEqual(migrate(engine, apply=True)["recorded_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(restart(schema_operation="check")["recorded_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], DROP_CREATE_RECEIPTS)

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_task_current")

    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_task_current index"):
            restart(schema_startup=policy)
        test.assertFalse(index_exists())

    # Fail after 0006 creates the index. Its DDL and receipt must roll back together.
    with engine.begin() as connection:
        stamp(connection, WATCHED_FYI)
    upgrade = command.upgrade

    def interrupt_after_upgrade(config, revision):
        upgrade(config, revision)
        migrations.require_current_events_index(config.attributes["connection"])
        raise RuntimeError("Fictional index migration failure")

    with patch.object(command, "upgrade", side_effect=interrupt_after_upgrade):
        with test.assertRaisesRegex(RuntimeError, "Fictional index migration failure"):
            restart()
    test.assertFalse(index_exists())
    test.assertEqual(migrate(engine)["recorded_revision"], WATCHED_FYI)

    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX events_task_current ON events (task_id, id) WHERE action <> 'log'")
    with test.assertRaisesRegex(ValueError, "requires the exact events_task_current index"):
        restart()
    test.assertTrue(index_exists())
    test.assertEqual(migrate(engine)["recorded_revision"], WATCHED_FYI)

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_task_current")
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], DROP_CREATE_RECEIPTS)
    test.assertTrue(index_exists())

    with engine.begin() as connection:
        stamp(connection, "0007_unknown")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "does not match the recognized schema"):
            restart(schema_startup=policy)


def replay_events_action_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Read the same ticket after the event index migration"
    board.action(owner, "create-task", {"title": title, "step": "Check the saved ticket."})
    current = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS,
               "recognized_revision": DROP_CREATE_RECEIPTS}
    predecessor = {**current, "recorded_revision": RELATIONSHIP_KINDS, "recognized_revision": RELATIONSHIP_KINDS}
    test.assertEqual(migrate(engine), current)

    expected = "CREATE INDEX events_action ON events (action, id)"
    with engine.begin() as connection:
        stamp(connection, RELATIONSHIP_KINDS)
        definition = migrations.index_definition(connection, "events", "events_action")
    test.assertTrue(definition)
    test.assertEqual(migrate(engine), predecessor)
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")
    test.assertEqual(migrate(engine, apply=True), {**predecessor, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.connect() as connection:
        test.assertEqual(migrations.index_definition(connection, "events", "events_action"), definition)

    for policy in ("auto", "validate-only"):
        reader, signed_id = board.login(restart(schema_startup=policy), "Avery")
        ticket = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((ticket["title"], ticket["dri"], signed_id), (title, owner_id, owner_id))

    test.assertEqual(restart(schema_operation="check"), current)
    test.assertEqual(restart(schema_operation="upgrade"), {**current, "applied_revision": DROP_CREATE_RECEIPTS})

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_action")
    with test.assertRaisesRegex(ValueError, "requires the exact events_action index"):
        migrate(engine)
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_action index"):
            restart(schema_startup=policy)
        test.assertNotIn("events_action", {index["name"] for index in inspect(engine).get_indexes("events")})

    with engine.begin() as connection:
        stamp(connection, RELATIONSHIP_KINDS)
    upgrade = command.upgrade

    def interrupt_after_upgrade(config, revision):
        upgrade(config, revision)
        migrations.require_events_action_index(config.attributes["connection"])
        raise RuntimeError("Interrupted event index migration")

    with patch.object(command, "upgrade", side_effect=interrupt_after_upgrade):
        with test.assertRaisesRegex(RuntimeError, "Interrupted event index migration"):
            restart()
    test.assertEqual(migrate(engine), predecessor)
    test.assertNotIn("events_action", {index["name"] for index in inspect(engine).get_indexes("events")})

    for definition in (
        "CREATE INDEX events_action ON events (id, action)",
        "CREATE INDEX events_action ON events (action, id) WHERE action IS NOT NULL",
        "CREATE UNIQUE INDEX events_action ON events (action, id)",
    ):
        with engine.begin() as connection:
            connection.exec_driver_sql(definition)
        with test.assertRaisesRegex(ValueError, "requires the exact events_action index"):
            restart(schema_operation="upgrade")
        test.assertEqual(migrate(engine), predecessor)
        with engine.begin() as connection:
            stamp(connection, DROP_CREATE_RECEIPTS)
        for policy in ("auto", "validate-only"):
            with test.assertRaisesRegex(ValueError, "requires the exact events_action index"):
                restart(schema_startup=policy)
        with engine.begin() as connection:
            stamp(connection, RELATIONSHIP_KINDS)
            connection.exec_driver_sql("DROP INDEX events_action")

    for apply_upgrade in (lambda: migrate(engine, apply=True), lambda: restart(schema_operation="upgrade"), restart):
        apply_upgrade()
        test.assertEqual(migrate(engine), current)
        with engine.begin() as connection:
            stamp(connection, RELATIONSHIP_KINDS)
            connection.exec_driver_sql("DROP INDEX events_action")

    with engine.begin() as connection:
        connection.exec_driver_sql(expected)
        stamp(connection, DROP_CREATE_RECEIPTS)
        connection.exec_driver_sql("DROP INDEX events_task_current")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_task_current index"):
            restart(schema_startup=policy)

    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX events_task_current ON events (task_id, id) "
                                   "WHERE action NOT IN ('source-event', 'log')")
        stamp(connection, "0010_unknown")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "does not match the recognized schema"):
            restart(schema_startup=policy)


def replay_review_recipient_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Keep the same ticket through the recipient index upgrade"
    board.action(owner, "create-task", {"title": title, "step": "Read the saved ticket."})
    current = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS,
               "recognized_revision": DROP_CREATE_RECEIPTS}
    predecessor = {**current, "recorded_revision": EVENTS_ACTION, "recognized_revision": EVENTS_ACTION}
    test.assertEqual(migrate(engine), current)

    expected = "CREATE INDEX events_review_recipient ON events (waiting_on, task_id) WHERE state = 'human_review'"
    with engine.begin() as connection:
        stamp(connection, EVENTS_ACTION)
        connection.exec_driver_sql("DROP INDEX events_review_recipient")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, revision):
        upgrade(config, revision)
        migrations.require_review_recipient_index(config.attributes["connection"])
        raise RuntimeError("Interrupted recipient index migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted recipient index migration"):
            restart()
    test.assertEqual(migrate(engine), predecessor)
    test.assertNotIn("events_review_recipient", {i["name"] for i in inspect(engine).get_indexes("events")})
    test.assertEqual(migrate(engine, apply=True), {**predecessor, "applied_revision": DROP_CREATE_RECEIPTS})

    for policy in ("auto", "validate-only"):
        reader, signed_id = board.login(restart(schema_startup=policy), "Avery")
        ticket = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((ticket["title"], ticket["dri"], signed_id), (title, owner_id, owner_id))

    test.assertEqual(restart(schema_operation="check"), current)
    test.assertEqual(restart(schema_operation="upgrade"), {**current, "applied_revision": DROP_CREATE_RECEIPTS})
    test.assertEqual(migrate(engine), current)

    check_index(test, restart, engine, "events_review_recipient", (
        expected.replace("waiting_on, task_id", "task_id, waiting_on"),
        expected.partition(" WHERE")[0],
        expected.replace("human_review", "ready"),
        expected.replace("CREATE INDEX", "CREATE UNIQUE INDEX"),
    ), previous=predecessor)

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_action")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_action index"):
            restart(schema_startup=policy)


def replay_events_task_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Read the same ticket after a schema rollback"
    board.action(owner, "create-task", {"title": title, "step": "Check the saved ticket."})
    current = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS, "recognized_revision": DROP_CREATE_RECEIPTS}
    predecessor = {**current, "recorded_revision": REVIEW_RECIPIENT, "recognized_revision": REVIEW_RECIPIENT}
    test.assertEqual(migrate(engine), current)

    with engine.begin() as connection:
        stamp(connection, REVIEW_RECIPIENT)
    # Existing ledgers already have the exact index.
    test.assertEqual(migrate(engine, apply=True), {**predecessor, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.begin() as connection:
        stamp(connection, REVIEW_RECIPIENT)
        connection.exec_driver_sql("DROP INDEX events_task")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, revision):
        upgrade(config, revision)
        migrations.require_events_task_index(config.attributes["connection"])
        raise RuntimeError("Interrupted ticket history index migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted ticket history index migration"):
            restart()
    test.assertEqual(migrate(engine), predecessor)
    test.assertNotIn("events_task", {index["name"] for index in inspect(engine).get_indexes("events")})
    test.assertEqual(restart(schema_operation="upgrade"), {**current, "applied_revision": DROP_CREATE_RECEIPTS})

    for policy in ("auto", "validate-only"):
        reader, signed_id = board.login(restart(schema_startup=policy), "Avery")
        ticket = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((ticket["title"], ticket["dri"], signed_id), (title, owner_id, owner_id))

    test.assertEqual(restart(schema_operation="check"), current)
    test.assertEqual(migrate(engine, apply=True), {**current, "applied_revision": DROP_CREATE_RECEIPTS})

    check_index(test, restart, engine, "events_task", (
        "CREATE INDEX events_task ON events (id, task_id)",
        "CREATE INDEX events_task ON events (task_id, id) WHERE task_id IS NOT NULL",
        "CREATE UNIQUE INDEX events_task ON events (task_id, id)",
    ), previous=predecessor)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_review_recipient")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_review_recipient index"):
            restart(schema_startup=policy)

    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX events_review_recipient ON events (waiting_on, task_id) "
                                   "WHERE state = 'human_review'")
        stamp(connection, "0012_unknown")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "does not match the recognized schema"):
            restart(schema_startup=policy)


def replay_report_index_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Preserve a signed ticket through the Reports index upgrade"
    board.action(owner, "create-task", {"title": title, "step": "Check the same ticket."})
    indexes = [("events_presence_time", "(id)")]
    if engine.dialect.name == "sqlite":
        indexes.append(("events_task_report_outcome", "(task_id, id) WHERE action = 'done'"))
    else:
        with engine.connect() as connection:
            test.assertIsNone(migrations.index_definition(connection, "events", "events_task_report_outcome"))

    revision = DROP_CREATE_RECEIPTS
    report = {"target_revision": revision, "recorded_revision": revision, "recognized_revision": revision}
    previous = {**report, "recorded_revision": EVENTS_TASK, "recognized_revision": EVENTS_TASK}

    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        stamp(connection, EVENTS_TASK)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": revision})

    with engine.begin() as connection:
        stamp(connection, EVENTS_TASK)
        for name, _ in indexes:
            connection.exec_driver_sql(f"DROP INDEX {name}")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_report_indexes(config.attributes["connection"])
        raise RuntimeError("Interrupted Reports index migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted Reports index migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    with engine.connect() as connection:
        for name, _ in indexes:
            test.assertIsNone(migrations.index_definition(connection, "events", name))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    for policy in ("auto", "validate-only"):
        reader, signed_id = board.login(restart(schema_startup=policy), "Avery")
        ticket = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((ticket["title"], ticket["dri"], signed_id), (title, owner_id, owner_id))
    test.assertEqual(restart(schema_operation="check"), report)
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": revision})

    for name, wrong in indexes:
        check_index(test, restart, engine, name, (f"CREATE INDEX {name} ON events {wrong}",), previous=previous)
        test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_task")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_task index"):
            restart(schema_startup=policy)


def replay_task_tags(test, board, restart, engine):
    upgrade = command.upgrade

    def interrupt(config, target):
        connection = config.attributes["connection"]
        test.assertTrue(inspect(connection).has_table("task_tags"))
        test.assertIsNone(migrations.index_definition(connection, "task_tags", "task_tags_by_tag"))
        upgrade(config, target)
        migrations.require_core_indexes(connection)
        raise RuntimeError("Interrupted after 0016")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted after 0016"):
            restart()
    test.assertFalse(inspect(engine).has_table("task_tags"))
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Keep tags", "step": "Read both tags."})
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO task_tags VALUES (1, 'Alpha'), (1, 'alpha')")
        connection.exec_driver_sql("DROP INDEX task_tags_by_tag")
        stamp(connection, GOAL_EVIDENCE)
    test.assertEqual(migrate(engine)["recognized_revision"], GOAL_EVIDENCE)
    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted after 0016"):
            migrate(engine, apply=True)
    test.assertEqual(migrate(engine)["recorded_revision"], GOAL_EVIDENCE)
    with engine.connect() as connection:
        test.assertIsNone(migrations.index_definition(connection, "task_tags", "task_tags_by_tag"))
    for policy in ("auto", "validate-only", "auto"):
        restart(schema_startup=policy)
        with engine.connect() as connection:
            migrations.require_core_indexes(connection)
            test.assertEqual(set(connection.exec_driver_sql("SELECT * FROM task_tags")), {(1, "Alpha"), (1, "alpha")})
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE task_tags")
    for action in (restart, lambda: restart(schema_startup="validate-only"), lambda: migrate(engine, apply=True)):
        with test.assertRaisesRegex(ValueError, "intact task_tags"):
            action()
    test.assertFalse(inspect(engine).has_table("task_tags"))
    with engine.begin() as connection:
        from taskboard_server.migrations.task_tags import SCHEMA
        from tasks_storage import postgres_ddl

        ddl = SCHEMA.replace("PRIMARY KEY (task_id, tag)", "PRIMARY KEY (tag)")
        connection.exec_driver_sql(postgres_ddl(ddl) if engine.dialect.name == "postgresql" else ddl)
        stamp(connection, GOAL_EVIDENCE)
    with test.assertRaisesRegex(ValueError, "intact task_tags"):
        migrate(engine, apply=True)


def replay_project_maintenance(test, restart, engine):
    from taskboard_server.migrations.project_maintenance import SCHEMA
    from tasks_storage import postgres_ddl

    with patch.object(migrations.command, "upgrade", side_effect=RuntimeError("injected failure")):
        with test.assertRaisesRegex(RuntimeError, "injected failure"):
            restart()
    test.assertFalse(inspect(engine).has_table("project_maintenance"))
    restart()
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO projects VALUES ('LAB', 'Research', NULL)")
        connection.exec_driver_sql("""
            INSERT INTO recurring_definitions
                (id, owner, schedule_key, title, step, cadence_hours, first_at, next_at, state)
            VALUES (100, 'Avery', 'research', 'Review', 'Plan', 24,
                    '2026-11-01T00:00:00Z', '2026-11-02T00:00:00Z', 'paused')
        """)
        connection.exec_driver_sql("""INSERT INTO project_maintenance VALUES ('LAB', 100, '["Avery"]')""")
        stamp(connection, migrations.WATCHED_FYI)
    for policy in ("auto", "validate-only", "auto"):
        restart(schema_startup=policy)
        with engine.connect() as connection:
            test.assertEqual(connection.exec_driver_sql("""
                SELECT project, definition_id, members, state FROM project_maintenance
                JOIN recurring_definitions ON definition_id = id
            """).all(), [("LAB", 100, '["Avery"]', "paused")])
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE project_maintenance")
    for action in (restart, lambda: restart(schema_startup="validate-only"), lambda: migrate(engine, apply=True)):
        with test.assertRaisesRegex(ValueError, "intact project_maintenance"):
            action()
    test.assertFalse(inspect(engine).has_table("project_maintenance"))

    for ddl in (SCHEMA.replace("NOT NULL UNIQUE", "NOT NULL"),
                SCHEMA.replace("REFERENCES projects (prefix)", "REFERENCES projects (prefix) ON DELETE CASCADE"),
                SCHEMA.replace("DEFAULT '[]'", "DEFAULT '{}'")):
        with test.subTest(ddl=ddl):
            with engine.begin() as connection:
                connection.exec_driver_sql(postgres_ddl(ddl) if engine.dialect.name == "postgresql" else ddl)
            with test.assertRaisesRegex(ValueError, "intact project_maintenance"):
                restart()
            with engine.begin() as connection:
                connection.exec_driver_sql("DROP TABLE project_maintenance")


def replay_milestones(test, board, restart, engine):
    from taskboard_server.migrations.milestones import SCHEMA
    from tasks_storage import postgres_ddl

    with patch.object(migrations.command, "upgrade", side_effect=RuntimeError("injected failure")):
        with test.assertRaisesRegex(RuntimeError, "injected failure"):
            restart()
    test.assertFalse(inspect(engine).has_table("milestones"))
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Check deployment", "step": "Review status."})
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO milestones VALUES (1, 'Release', '[]')")
        stamp(connection, migrations.WATCHED_FYI)
    for policy in ("auto", "validate-only", "auto"):
        restart(schema_startup=policy)
        with engine.connect() as connection:
            test.assertEqual(connection.exec_driver_sql("SELECT * FROM milestones").all(), [(1, "Release", "[]")])
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE milestones")
    for action in (restart, lambda: restart(schema_startup="validate-only"), lambda: migrate(engine, apply=True)):
        with test.assertRaisesRegex(ValueError, "intact milestones"):
            action()
    test.assertFalse(inspect(engine).has_table("milestones"))
    with engine.begin() as connection:
        ddl = SCHEMA.replace("REFERENCES tasks (id)", "REFERENCES tasks (id) ON DELETE CASCADE")
        connection.exec_driver_sql(postgres_ddl(ddl) if engine.dialect.name == "postgresql" else ddl)
    with test.assertRaisesRegex(ValueError, "intact milestones"):
        restart()


def replay_ask_rechecks(test, board, restart, engine):
    from taskboard_server.migrations.ask_rechecks import ACKS, DEFERRALS, RECHECK_TABLES

    def rows(table):
        with engine.connect() as connection:
            return connection.exec_driver_sql(f"SELECT * FROM {table} ORDER BY requester, cue_key").all()

    restart()
    with engine.begin() as connection:
        for table in RECHECK_TABLES:
            connection.exec_driver_sql(f"DROP TABLE {table}")
        stamp(connection, migrations.WATCHED_FYI)
    with patch.object(migrations.command, "upgrade", side_effect=RuntimeError("injected failure")):
        with test.assertRaisesRegex(RuntimeError, "injected failure"):
            migrate(engine, apply=True)
    for table in RECHECK_TABLES:
        test.assertFalse(inspect(engine).has_table(table))
    migrate(engine, apply=True)

    # The first 0005 layout with rechecks had only acknowledgments.
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {DEFERRALS}")
        connection.exec_driver_sql(f"INSERT INTO {ACKS} VALUES ('one', 'same', '2030-01-01T00:00:00Z')")
        stamp(connection, migrations.WATCHED_FYI)
    original = rows(ACKS)
    restart()
    test.assertEqual(rows(ACKS), original)
    test.assertEqual(rows(DEFERRALS), [])
    with engine.begin() as connection:
        for table in RECHECK_TABLES:
            if table == DEFERRALS:
                connection.exec_driver_sql(f"INSERT INTO {table} VALUES ('three', 'same', '2030-01-01T00:00:00Z')")
            connection.exec_driver_sql(f"INSERT INTO {table} VALUES ('two', 'same', '2030-01-02T00:00:00Z')")
            connection.exec_driver_sql(f"INSERT INTO {table} VALUES ('two', 'other', '2030-01-03T00:00:00Z')")
        stamp(connection, migrations.WATCHED_FYI)
    saved = {table: rows(table) for table in RECHECK_TABLES}
    for policy in ("auto", "validate-only", "auto"):
        app = restart(schema_startup=policy)
        test.assertEqual({table: rows(table) for table in RECHECK_TABLES}, saved)
    board.replay_cli_ask_recheck_deferral(app)
    for table in RECHECK_TABLES:
        test.assertTrue(set(saved[table]).issubset(rows(table)))

    for table in (DEFERRALS, ACKS):
        with engine.begin() as connection:
            connection.exec_driver_sql(f"DROP TABLE {table}")
        for action in (restart, lambda: restart(schema_startup="validate-only"), lambda: migrate(engine, apply=True)):
            with test.assertRaisesRegex(ValueError, f"Missing {table}"):
                action()
        test.assertFalse(inspect(engine).has_table(table))
        with engine.begin() as connection:
            connection.exec_driver_sql(RECHECK_TABLES[table])
            connection.exec_driver_sql(f"CREATE UNIQUE INDEX lost_scope ON {table} (cue_key)")
        with test.assertRaisesRegex(ValueError, f"intact {table}"):
            restart()
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX lost_scope")
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {ACKS}")
        stamp(connection, migrations.WATCHED_FYI)
    with test.assertRaisesRegex(ValueError, f"Missing {ACKS}"):
        restart()


def replay_decision_reminders(test, board, restart, engine):
    from taskboard_server.migrations.decision_reminders import DECISION_REMINDER_SCHEMA

    def rows():
        with engine.connect() as connection:
            return connection.exec_driver_sql(
                "SELECT request_event_id, remind_on FROM decision_reminders"
            ).all()

    def save(day):
        result = board.call(sam, path, method="PUT", json={"date": day}).json
        test.assertEqual(result, {"id": request, "remind_on": day})
        test.assertEqual(rows(), [(request, day)] if day else [])

    restart()
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE decision_reminders")
        stamp(connection, migrations.WATCHED_FYI)
    with patch.object(migrations.command, "upgrade", side_effect=RuntimeError("injected failure")):
        with test.assertRaisesRegex(RuntimeError, "injected failure"):
            migrate(engine, apply=True)
    test.assertFalse(inspect(engine).has_table("decision_reminders"))
    migrate(engine, apply=True)
    test.assertEqual(rows(), [])
    app = restart(schema_startup="validate-only")
    owner, _ = board.login(app, "Avery")
    sam, actor = board.login(app, "Sam")
    key = board.action(owner, "create-task", {"title": "Export", "step": "Choose."})["receipt"].split()[0]
    board.action(owner, "advance-task", {"id": key, "transition": "start", "note": "Collect examples."})
    board.action(owner, "advance-task", {
        "id": key, "transition": "assign-human", "note": "Which format?", "on": actor,
        "options": json.dumps(["CSV", "JSON"]), "url": "https://example.test/sample", "selection_mode": "single",
    })
    route = "/api/v1/notifications/decisions"
    request = board.call(sam, route).json["items"][0]["decision_request_id"]
    path = f"{route}/{key}/{request}/reminder"
    save("2099-01-01")
    with engine.begin() as connection:
        stamp(connection, migrations.WATCHED_FYI)
    for policy in ("auto", "validate-only", "auto"):
        app = restart(schema_startup=policy)
        test.assertEqual(rows(), [(request, "2099-01-01")])
    sam, _ = board.login(app, "Sam")
    save("2099-03-04")
    app = restart()
    test.assertEqual(rows(), [(request, "2099-03-04")])
    sam, _ = board.login(app, "Sam")
    save(None)
    save("2099-05-06")
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE decision_reminders")
    for action in (restart, lambda: restart(schema_startup="validate-only"), lambda: migrate(engine, apply=True)):
        with test.assertRaisesRegex(ValueError, "Missing decision_reminders"):
            action()
    with engine.begin() as connection:
        stamp(connection, migrations.WATCHED_FYI)
    with test.assertRaisesRegex(ValueError, "Missing decision_reminders"):
        restart()
    with engine.begin() as connection:
        ddl = DECISION_REMINDER_SCHEMA.replace("REFERENCES events (id)", "REFERENCES events (id) ON DELETE CASCADE")
        if engine.dialect.name == "postgresql":
            from tasks_storage import postgres_ddl
            ddl = postgres_ddl(ddl)
        connection.exec_driver_sql(ddl)
    with test.assertRaisesRegex(ValueError, "intact decision_reminders"):
        restart()


def replay_retirements(test, board, restart, engine):
    table = "recurring_review_retirements"
    index = table + "_task"

    def history():
        with engine.connect() as connection:
            return connection.exec_driver_sql("SELECT * FROM recurring_review_retirements").all()

    restart()
    # Emulate a pre-feature ledger. DDL must roll back with the rest of the upgrade.
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {table}")
        stamp(connection, migrations.WATCHED_FYI)
    with patch.object(migrations.command, "upgrade", side_effect=RuntimeError("injected failure")):
        with test.assertRaisesRegex(RuntimeError, "injected failure"):
            migrate(engine, apply=True)
    test.assertFalse(inspect(engine).has_table(table))
    migrate(engine, apply=True)
    test.assertEqual(history(), [])
    restart(schema_startup="validate-only")
    ddl, create_index = migrations.RETIREMENT_SCHEMA

    def replace_table(statement):
        with engine.begin() as connection:
            connection.exec_driver_sql(f"DROP TABLE {table}")
            connection.exec_driver_sql(statement)
            connection.exec_driver_sql(create_index)

    event = "REFERENCES events (id)"
    occurrence = "REFERENCES recurring_occurrences (definition_id, due_at)"
    for damaged in (
        ddl.replace(event, ""),
        ddl.replace(event, event + " ON DELETE CASCADE"),
        ddl.replace(occurrence, occurrence + " ON UPDATE CASCADE"),
    ):
        replace_table(damaged)
        for policy in ("auto", "validate-only"):
            with test.assertRaisesRegex(ValueError, "intact recurring_review_retirements"):
                restart(schema_startup=policy)
        with test.assertRaisesRegex(ValueError, "intact recurring_review_retirements"):
            migrate(engine, apply=True)
    replace_table(ddl)

    app = restart()
    owner, _ = board.login(app, "Avery")
    with patch("tasks_core.timestamp", return_value="2030-01-01T00:00:00Z"):
        ticket = board.action(owner, "create-task", {"title": "Review", "step": "Check history."})["receipt"].split()[0]
        board.action(owner, "ticket-recurrence", {
            "id": ticket, "change": "enable", "cadence_hours": 4, "next_at": "2030-01-01T04:00:00Z",
        })
        board.action(owner, "ticket-recurrence", {"id": ticket, "change": "disable"})

    saved = history()
    test.assertEqual(len(saved), 1)
    # Later 0005 ledgers already contain retirement history. Adopt it in place.
    with engine.begin() as connection:
        stamp(connection, migrations.WATCHED_FYI)
    for policy in ("auto", "validate-only", "auto"):
        restart(schema_startup=policy)
        test.assertEqual(history(), saved)
    check_index(test, restart, engine, index, [
        f"CREATE INDEX {index} ON {table} (task_id, event_id)",
        f"CREATE UNIQUE INDEX {index} ON {table} (task_id, event_id DESC)",
    ], table=table)
    test.assertEqual(history(), saved)
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {table}")
    for action in (restart, lambda: migrate(engine, apply=True), lambda: restart(schema_operation="upgrade")):
        with test.assertRaisesRegex(ValueError, table):
            action()
        test.assertFalse(inspect(engine).has_table(table))

    # The retirement feature arrived during 0005. Never erase evidence of prior use.
    with engine.begin() as connection:
        stamp(connection, migrations.WATCHED_FYI)
    with test.assertRaisesRegex(ValueError, table):
        restart()


def replay_merge_queue_index(test, board, restart, engine):
    from taskboard_server.migrations.merge_queue import CREATE_INDEX, CREATE_QUEUE
    from tasks_storage import postgres_ddl

    app = restart()

    def rebuild_queue(ddl):
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE merge_candidates")
            connection.exec_driver_sql(postgres_ddl(ddl) if engine.dialect.name == "postgresql" else ddl)
            connection.exec_driver_sql(CREATE_INDEX)

    # One unique key is insufficient unless it matches the submit conflict target.
    rebuild_queue(CREATE_QUEUE.replace("UNIQUE (task_id, candidate, target)", "UNIQUE (task_id)"))
    for receipt in migrations.WAIT_LINK_REVISIONS:
        with engine.begin() as connection:
            stamp(connection, receipt)
        for check in (lambda: migrate(engine), lambda: migrate(engine, apply=True),
                      lambda: restart(schema_startup="validate-only"), restart):
            with test.assertRaisesRegex(ValueError, "unexpected unique"):
                check()
    rebuild_queue(CREATE_QUEUE)
    with engine.begin() as connection:
        stamp(connection, DROP_CREATE_RECEIPTS)

    owner, _ = board.login(app, "Avery")
    reviewer, _ = board.login(app, "Blake")
    board.action(owner, "create-task", {"title": "Review", "step": "Check the queue."})
    board.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Review."})

    def submit(candidate):
        board.merge_activity(owner, "T-1", "submit", candidate=candidate)
        board.merge_activity(reviewer, "T-1", "review", candidate=candidate)

    def rows():
        with engine.connect() as connection:
            return connection.exec_driver_sql("SELECT * FROM merge_candidates ORDER BY submission_event_id").all()

    submit("a" * 40)
    before = rows()

    def recorded():
        with engine.connect() as connection:
            return connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar_one()

    # An extra unique key blocks the next submission for the same ticket.
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE UNIQUE INDEX only_one_per_ticket ON merge_candidates (task_id)")
    with test.assertRaisesRegex(ValueError, "unexpected unique"):
        migrate(engine)
    with engine.begin() as connection:
        stamp(connection, migrations.ATTENTION_INDEXES)
        connection.exec_driver_sql("DROP INDEX merge_candidates_latest")
    for upgrade in (lambda: migrate(engine), lambda: migrate(engine, apply=True), restart):
        with test.assertRaisesRegex(ValueError, "unexpected unique"):
            upgrade()
        test.assertEqual(recorded(), migrations.ATTENTION_INDEXES)
        test.assertEqual(rows(), before)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX only_one_per_ticket")
        connection.exec_driver_sql("CREATE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC)")

    submit("b" * 40)
    before = rows()
    test.assertEqual(len(before), 2)
    # A direct upgrade must never record a target its own next check rejects.
    for definition in ("CREATE INDEX merge_candidates_latest ON merge_candidates (task_id)",
                       "CREATE UNIQUE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC)"):
        with engine.begin() as connection:
            stamp(connection, migrations.ATTENTION_INDEXES)
            connection.exec_driver_sql("DROP INDEX merge_candidates_latest")
            connection.exec_driver_sql(definition)
        for upgrade in (lambda: migrate(engine), lambda: migrate(engine, apply=True), restart):
            with test.assertRaisesRegex(ValueError, "exact merge_candidates_latest"):
                upgrade()
            test.assertEqual(recorded(), migrations.ATTENTION_INDEXES)
            test.assertEqual(rows(), before)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX merge_candidates_latest")
    with test.assertRaisesRegex(ValueError, "exact merge_candidates_latest"):
        restart()
    test.assertEqual(migrate(engine)["recorded_revision"], migrations.ATTENTION_INDEXES)
    with engine.connect() as connection:
        test.assertIsNone(migrations.index_definition(connection, "merge_candidates", "merge_candidates_latest"))
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(migrate(engine)["recognized_revision"], DROP_CREATE_RECEIPTS)
    with engine.begin() as connection:
        stamp(connection, migrations.ATTENTION_INDEXES)
        connection.exec_driver_sql("DROP INDEX merge_candidates_latest")
    with patch.object(command, "upgrade", side_effect=RuntimeError("injected upgrade failure")):
        with test.assertRaisesRegex(RuntimeError, "injected upgrade failure"):
            migrate(engine, apply=True)
    with engine.connect() as connection:
        test.assertIsNone(migrations.index_definition(connection, "merge_candidates", "merge_candidates_latest"))
    test.assertEqual(migrate(engine)["recorded_revision"], migrations.ATTENTION_INDEXES)
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(rows(), before)
    check_index(test, restart, engine, "merge_candidates_latest", [
        "CREATE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id)",
        "CREATE UNIQUE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC)",
        "CREATE INDEX merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC) WHERE task_id > 0",
    ], table="merge_candidates")
    test.assertEqual(rows(), before)
    reader, _ = board.login(restart(), "Avery")
    queue = board.call(reader, "/api/v1/merge-queue").get_json()["items"]
    test.assertEqual([entry["candidate"] for entry in queue], ["b" * 40])

    with engine.begin() as connection:
        stamp(connection, migrations.ATTENTION_INDEXES)
        connection.exec_driver_sql("DROP INDEX merge_candidates_latest")
        connection.exec_driver_sql("ALTER TABLE merge_candidates RENAME COLUMN candidate TO wrong_candidate")
    with test.assertRaisesRegex(ValueError, "intact merge_candidates"):
        migrate(engine, apply=True)
    with engine.begin() as connection:
        test.assertIsNone(migrations.index_definition(connection, "merge_candidates", "merge_candidates_latest"))
        connection.exec_driver_sql("DROP TABLE merge_candidates")
    for upgrade in (lambda: migrate(engine), lambda: migrate(engine, apply=True), restart):
        with test.assertRaisesRegex(ValueError, "merge_candidates.*verified backup"):
            upgrade()
        test.assertEqual(recorded(), migrations.ATTENTION_INDEXES)
    for receipt in migrations.WAIT_LINK_REVISIONS:
        with engine.begin() as connection:
            stamp(connection, receipt)
        with patch.object(migrations, "bootstrap_settings") as bootstrap:
            for options in ({"schema_startup": "validate-only"}, {"schema_startup": "auto"},
                            {"schema_operation": "upgrade"}):
                with test.assertRaisesRegex(ValueError, "merge_candidates.*verified backup"):
                    restart(**options)
            bootstrap.assert_not_called()
        with engine.connect() as connection:
            test.assertFalse(inspect(connection).has_table("merge_candidates"))


def replay_stamped_intake_errors(test, restart, engine):
    restart()
    with engine.begin() as db:
        test.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM intake_errors").scalar(), 0)
        db.exec_driver_sql("""INSERT INTO sources (kind, source_key, target)
                              VALUES ('github', 'example/tasks#1', 'test')""")
        test.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM source_deliveries").scalar(), 0)
        db.exec_driver_sql("INSERT INTO source_deliveries VALUES (1, 'github:comment:1')")
        db.exec_driver_sql("""INSERT INTO intake_errors VALUES
                              (1, 'timeline', 'missing', '2026-11-19T15:00:00Z')""")

    for revision in (DROP_CREATE_RECEIPTS, migrations.REQUESTER_REVIEWS, migrations.SUMMARY_OWNER, migrations.TICKET_CREATES, migrations.RELEASE_LOOKUP, WAKE_AUDIT, REFERENCE_LOOKUP, migrations.RELEASE_WATCHES, migrations.ATTENTION_WAIT_LINKS):
        with engine.begin() as db:
            if revision in (migrations.REQUESTER_REVIEWS, migrations.SUMMARY_OWNER, migrations.TICKET_CREATES, migrations.RELEASE_LOOKUP, WAKE_AUDIT, REFERENCE_LOOKUP, migrations.RELEASE_WATCHES):
                if revision == migrations.REQUESTER_REVIEWS:
                    db.exec_driver_sql(legacy_creates.TABLE)
                stamp(db, revision)
            elif revision == migrations.ATTENTION_WAIT_LINKS:
                db.exec_driver_sql("DROP TABLE github_release_watches")
                stamp(db, revision)
        for table in ("intake_errors", "source_deliveries", "task_link_exclusions", "task_references"):
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE {table} RENAME TO saved_table")
            for policy in ("auto", "validate-only"):
                with test.subTest(revision=revision, policy=policy, table=table):
                    with patch.object(migrations, "bootstrap_settings") as bootstrap:
                        with test.assertRaisesRegex(ValueError, f"{table}.*verified backup"):
                            restart(schema_startup=policy)
                        bootstrap.assert_not_called()
                    test.assertFalse(inspect(engine).has_table(table))
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE saved_table RENAME TO {table}")
        restart(schema_startup="validate-only")
        with engine.connect() as db:
            test.assertEqual(db.exec_driver_sql("SELECT source_id, delivery_key FROM source_deliveries").all(),
                             [(1, "github:comment:1")])
            test.assertEqual(db.exec_driver_sql("SELECT source_id, stage, error, at FROM intake_errors").all(),
                             [(1, "timeline", "missing", "2026-11-19T15:00:00Z")])


def replay_release_watch_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Keep the Goal", "step": "Check the watch."})
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE github_release_watches")
        stamp(connection, migrations.ATTENTION_WAIT_LINKS)
        connection.exec_driver_sql("""INSERT INTO goal_outcomes (goal_id, project, owner, author, title, state)
                                      VALUES ('native', 'T', 'Avery', 'Avery', 'Check release', 'open')""")
        connection.exec_driver_sql("INSERT INTO goal_outcome_work (goal_id, task_id) VALUES ('native', 1)")
    test.assertEqual(migrate(engine), {"recognized_revision": migrations.ATTENTION_WAIT_LINKS,
                                      "recorded_revision": migrations.ATTENTION_WAIT_LINKS,
                                      "target_revision": migrations.ATTENTION_WAIT_LINKS})
    restart(schema_startup="validate-only")
    test.assertEqual(restart(schema_operation="check")["recorded_revision"], migrations.ATTENTION_WAIT_LINKS)
    test.assertFalse(inspect(engine).has_table("github_release_watches"))

    with test.assertRaisesRegex(RuntimeError, "abort after migration"):
        with migrations.migration(engine, apply=True, explicit_upgrade=True) as (_, report):
            test.assertEqual(report["applied_revision"], REFERENCE_LOOKUP)
            raise RuntimeError("abort after migration")
    test.assertEqual(migrate(engine)["recorded_revision"], migrations.ATTENTION_WAIT_LINKS)
    test.assertFalse(inspect(engine).has_table("github_release_watches"))
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], REFERENCE_LOOKUP)
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], WAKE_AUDIT)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX release_tasks_by_task")
    restart(schema_startup="validate-only")
    test.assertEqual(migrate(engine)["recorded_revision"], WAKE_AUDIT)
    with test.assertRaisesRegex(RuntimeError, "abort after lookup"):
        with migrations.migration(engine, apply=True, explicit_upgrade=True) as (connection, report):
            test.assertEqual(report["applied_revision"], migrations.RELEASE_LOOKUP)
            migrations.require_release_lookup(connection)
            raise RuntimeError("abort after lookup")
    test.assertEqual(migrate(engine)["recorded_revision"], WAKE_AUDIT)
    with engine.begin() as connection:
        test.assertIsNone(migrations.index_definition(connection, "release_tasks", "release_tasks_by_task"))
        connection.exec_driver_sql("CREATE INDEX release_tasks_by_task ON release_tasks (batch_id, task_id)")
    with test.assertRaisesRegex(ValueError, "release_tasks_by_task"):
        migrate(engine, apply=True)
    test.assertEqual(migrate(engine)["recorded_revision"], WAKE_AUDIT)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX release_tasks_by_task")
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], migrations.RELEASE_LOOKUP)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], migrations.REQUEST_TAGS)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], migrations.TICKET_CREATES)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], migrations.SUMMARY_OWNER)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], migrations.REQUESTER_REVIEWS)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], DROP_CREATE_RECEIPTS)
    restart(schema_startup="validate-only")
    restart()
    with engine.begin() as connection:
        test.assertEqual(connection.exec_driver_sql("SELECT goal_id, task_id FROM goal_outcome_work").all(),
                         [("native", 1)])
        connection.exec_driver_sql("CREATE UNIQUE INDEX broken_watch ON github_release_watches(task_id)")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "github_release_watches"):
            restart(schema_startup=policy)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX broken_watch")
        stamp(connection, "0021_unknown")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "recognized schema"):
            restart(schema_startup=policy)
    with engine.begin() as connection:
        stamp(connection, DROP_CREATE_RECEIPTS)
        connection.exec_driver_sql("DROP TABLE github_release_watches")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "github_release_watches"):
            restart(schema_startup=policy)


def replay_wait_link_compatibility(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Keep the link", "step": "Check the wait."})
    for transition in ("start", "update", "update"):
        board.action(owner, "advance-task", {"id": "T-1", "transition": transition, "note": "Check the link."})
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE attention_wait_links")
        stamp(connection, migrations.ATTENTION_INDEXES)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], DROP_CREATE_RECEIPTS)
    with engine.begin() as connection:
        migrations.require_wait_links(connection)
        ids = connection.exec_driver_sql("SELECT id FROM events WHERE task_id = 1 ORDER BY id LIMIT 4").scalars().all()
        for number, event in ((101, ids[0]), (102, ids[3])):
            connection.exec_driver_sql(
                "INSERT INTO attention_requests (id, task_id, sender, recipient, reason, links, raised_at) "
                f"VALUES ({number}, 1, 'Avery', 'Blake', 'Check', '[]', '2026-12-13T00:00:00Z')"
            )
            connection.exec_driver_sql(f"INSERT INTO attention_wait_links (request_id, event_id) VALUES ({number}, {event})")
        connection.exec_driver_sql(f"UPDATE attention_wait_links SET ready_event_id = {ids[1]} WHERE request_id = 101")
        connection.exec_driver_sql("DROP INDEX attention_wait_event")
        connection.exec_driver_sql("ALTER TABLE attention_wait_links DROP COLUMN started_event_id")
        stamp(connection, migrations.ATTENTION_INDEXES)

    def snapshot():
        with engine.connect() as connection:
            revision = connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar_one()
            index = migrations.index_definition(connection, "attention_wait_links", "attention_wait_event")
            rows = connection.exec_driver_sql("SELECT * FROM attention_wait_links ORDER BY request_id").all()
            return revision, index, rows

    legacy = snapshot()
    with test.assertRaisesRegex(ValueError, "started_event_id"):
        restart(schema_startup="validate-only")
    test.assertEqual(snapshot(), legacy)
    prepare = tasks_service.ledger.upgrade_completion_parks

    def interrupt(db):
        prepare(db)
        raise RuntimeError("Interrupted wait repair")

    with patch.object(tasks_service.ledger, "upgrade_completion_parks", interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted wait repair"):
            restart()
    test.assertEqual(snapshot(), legacy)
    restart()
    test.assertEqual(snapshot()[2], [(101, ids[0], ids[1], None), (102, ids[3], None, None)])
    with engine.begin() as connection:
        connection.exec_driver_sql(f"UPDATE attention_wait_links SET started_event_id = {ids[2]} WHERE request_id = 101")
        connection.exec_driver_sql("DROP INDEX attention_wait_event")
        stamp(connection, migrations.ATTENTION_INDEXES)
    missing = snapshot()
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")
    test.assertEqual(snapshot(), missing)
    restart()
    expected = snapshot()
    test.assertEqual(expected[0], DROP_CREATE_RECEIPTS)
    test.assertTrue(expected[1])
    test.assertEqual(expected[2], [(101, *ids[:3]), (102, ids[3], None, None)])
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX attention_wait_event")
        connection.exec_driver_sql("CREATE INDEX attention_wait_event ON attention_wait_links (ready_event_id)")
        stamp(connection, migrations.ATTENTION_INDEXES)
    malformed = snapshot()
    with test.assertRaisesRegex(ValueError, "attention_wait_event"):
        restart(schema_operation="upgrade")
    test.assertEqual(snapshot(), malformed)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX attention_wait_event")
    restart(schema_operation="upgrade")
    restart(schema_startup="validate-only")
    test.assertEqual(snapshot(), expected)

    check_index(test, restart, engine, "attention_wait_event", [
        "CREATE INDEX attention_wait_event ON attention_wait_links (ready_event_id)",
        "CREATE UNIQUE INDEX attention_wait_event ON attention_wait_links (event_id)",
        "CREATE INDEX attention_wait_event ON attention_wait_links (event_id) WHERE ready_event_id IS NULL",
    ], table="attention_wait_links")
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(restart(schema_operation="upgrade")["applied_revision"], DROP_CREATE_RECEIPTS)
    test.assertEqual(snapshot(), expected)
    owner, _ = board.login(restart(), "Avery")
    test.assertEqual(board.action(owner, "task", query_string={"id": "T-1"})["task"]["title"], "Keep the link")

    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE attention_wait_links DROP COLUMN started_event_id")
    damaged = snapshot()
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "attention_wait_links"):
            restart(schema_startup=policy)
        test.assertEqual(snapshot(), damaged)

    # New waits omit ready_event_id. A default would silently resolve them.
    with engine.begin() as connection:
        kind = "BIGINT" if engine.dialect.name == "postgresql" else "INTEGER"
        connection.exec_driver_sql("DELETE FROM attention_wait_links")
        connection.exec_driver_sql("ALTER TABLE attention_wait_links DROP COLUMN ready_event_id")
        connection.exec_driver_sql(
            f"ALTER TABLE attention_wait_links ADD COLUMN ready_event_id {kind} DEFAULT {ids[0]} REFERENCES events(id)"
        )
        connection.exec_driver_sql(
            f"ALTER TABLE attention_wait_links ADD COLUMN started_event_id {kind} REFERENCES events(id)"
        )
        connection.exec_driver_sql(f"INSERT INTO attention_wait_links VALUES (101, {ids[0]}, {ids[1]}, {ids[2]})")
        connection.exec_driver_sql(
            f"INSERT INTO attention_wait_links (request_id, event_id, started_event_id) VALUES (102, {ids[3]}, {ids[3]})"
        )
    inherited = snapshot()
    test.assertEqual(inherited[:2], expected[:2])
    test.assertEqual(inherited[2], [(101, *ids[:3]), (102, ids[3], ids[0], ids[3])])
    for policy in ("validate-only", "auto"):
        with test.assertRaisesRegex(ValueError, "ready_event_id"):
            restart(schema_startup=policy)
        test.assertEqual(snapshot(), inherited)

    with engine.begin() as connection:
        stamp(connection, migrations.ATTENTION_INDEXES)
    inherited_legacy = snapshot()
    with test.assertRaisesRegex(ValueError, "ready_event_id"):
        restart(schema_operation="upgrade")
    test.assertEqual(snapshot(), inherited_legacy)


def replay_attention_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Keep the request", "step": "Check the reply."})
    revision = DROP_CREATE_RECEIPTS
    # Bare Alembic upgrades bypass the service's ledger preparation.
    with engine.begin() as connection:
        for table in ("attention_wait_links", "attention_fyi_revisions", "ticket_rollouts", "attention_requests"):
            connection.exec_driver_sql(f"DROP TABLE {table}")
        stamp(connection, migrations.TASKNOTE_SNAPSHOTS)
    with test.assertRaisesRegex(ValueError, "ticket_rollouts"):
        migrate(engine, apply=True)
    # Restore both dependencies from the known empty fixture before upgrade.
    from tasks_storage import postgres_ddl
    from taskboard_server.migrations.attention import ATTENTION_SCHEMA
    with engine.begin() as connection:
        for ddl in (ATTENTION_SCHEMA, rollout_storage.CREATE):
            connection.exec_driver_sql(postgres_ddl(ddl) if engine.dialect.name == "postgresql" else ddl)
    with test.assertRaisesRegex(ValueError, "Missing attention_fyi_revisions"):
        migrate(engine, apply=True)
    # This known empty fixture lost its private history table too.
    with engine.begin() as connection:
        migrations.fyi_history.install(connection)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], revision)
    restart(schema_startup="auto")
    with engine.begin() as connection:
        migrations.require_attention_indexes(connection)
        for number in (1, 2):
            connection.exec_driver_sql(
                "INSERT INTO attention_requests (id, task_id, sender, recipient, reason, links, raised_at) "
                f"VALUES ({number}, 1, 'Avery', 'Blake', 'Check', '[]', '2026-12-13T00:00:00Z')"
            )
        connection.exec_driver_sql("DROP INDEX attention_request_key")
        connection.exec_driver_sql("DROP INDEX attention_recipient")
        connection.exec_driver_sql("ALTER TABLE attention_requests DROP COLUMN request_key")
        stamp(connection, migrations.TASKNOTE_SNAPSHOTS)
    report = {"target_revision": revision, "recorded_revision": revision, "recognized_revision": revision}
    previous = {**report, "recorded_revision": migrations.TASKNOTE_SNAPSHOTS,
                "recognized_revision": migrations.TASKNOTE_SNAPSHOTS}
    test.assertEqual(migrate(engine), previous)
    with test.assertRaisesRegex(ValueError, "missing attention_requests.request_key"):
        restart(schema_startup="validate-only")
    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_attention_indexes(config.attributes["connection"])
        raise RuntimeError("Interrupted attention migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted attention migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    test.assertNotIn("request_key", {c["name"] for c in inspect(engine).get_columns("attention_requests")})
    test.assertFalse(inspect(engine).get_indexes("attention_requests"))
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": revision})
    test.assertEqual(migrate(engine), report)
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": revision})
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    check_index(test, restart, engine, "attention_recipient", [
        "CREATE INDEX attention_recipient ON attention_requests (id, recipient)",
    ], table="attention_requests")
    check_index(test, restart, engine, "attention_request_key", [
        "CREATE INDEX attention_request_key ON attention_requests (task_id, sender, request_key)",
        "CREATE UNIQUE INDEX attention_request_key ON attention_requests (task_id, sender, request_key) "
        "WHERE request_key IS NOT NULL",
    ], table="attention_requests")
    for policy in ("auto", "validate-only"):
        reader, _ = board.login(restart(schema_startup=policy), "Avery")
        task = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual(task["title"], "Keep the request")
    with engine.begin() as connection:
        stamp(connection, "0019_unknown")
    with test.assertRaisesRegex(ValueError, "recorded Taskboard revision"):
        migrate(engine, apply=True)
    with engine.begin() as connection:
        stamp(connection, revision)
    with engine.connect() as connection:
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN")
        connection.exec_driver_sql("ALTER TABLE attention_requests RENAME COLUMN reason TO old_reason")
        with test.assertRaisesRegex(ValueError, "requires attention_requests.reason"):
            migrations.require_attention_indexes(connection)
        connection.exec_driver_sql("ALTER TABLE attention_requests RENAME COLUMN old_reason TO reason")
        connection.exec_driver_sql("DROP INDEX attention_request_key")
        connection.exec_driver_sql("ALTER TABLE attention_requests RENAME COLUMN request_key TO old_key")
        connection.exec_driver_sql("ALTER TABLE attention_requests ADD COLUMN request_key INTEGER")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX attention_request_key ON attention_requests (task_id, sender, request_key)"
        )
        with test.assertRaisesRegex(ValueError, "nullable text request_key"):
            migrations.require_attention_indexes(connection)
        connection.rollback()
    with engine.begin() as connection:
        test.assertEqual(connection.exec_driver_sql(
            "SELECT count(*) FROM attention_requests WHERE request_key IS NULL"
        ).scalar_one(), 2)
        connection.exec_driver_sql("DROP TABLE tasknote_snapshots")
    with test.assertRaisesRegex(ValueError, "0017 requires"):
        restart(schema_startup="auto")


def replay_snapshot_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Review the note", "step": "Compare the digest."})
    report = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS,
              "recognized_revision": DROP_CREATE_RECEIPTS}
    previous = {**report, "recorded_revision": CORE_INDEXES, "recognized_revision": CORE_INDEXES}
    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO tasknote_snapshots VALUES (1, 'original')")
        stamp(connection, CORE_INDEXES)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": DROP_CREATE_RECEIPTS})
    for policy in ("validate-only", "auto"):
        restart(schema_startup=policy)
        with engine.connect() as connection:
            test.assertEqual(connection.exec_driver_sql("SELECT digest FROM tasknote_snapshots").scalar_one(), "original")
        test.assertEqual(migrate(engine), report)

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE tasknote_snapshots")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "0017 requires"):
            restart(schema_startup=policy)
    with engine.begin() as connection:
        stamp(connection, CORE_INDEXES)
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_tasknote_snapshots(config.attributes["connection"])
        raise RuntimeError("Interrupted snapshot migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted snapshot migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    test.assertFalse(inspect(engine).has_table("tasknote_snapshots"))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": DROP_CREATE_RECEIPTS})
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE tasknote_snapshots")
        id_type = "BIGINT" if connection.dialect.name == "postgresql" else "INTEGER"
        connection.exec_driver_sql(f"CREATE TABLE tasknote_snapshots (task_id {id_type} PRIMARY KEY, digest TEXT NOT NULL)")
        connection.exec_driver_sql("INSERT INTO tasknote_snapshots VALUES (1, 'keep')")
        stamp(connection, CORE_INDEXES)
    with test.assertRaisesRegex(ValueError, "0017 requires"):
        restart(schema_operation="upgrade")
    test.assertEqual(migrate(engine), previous)
    with engine.begin() as connection:
        test.assertEqual(connection.exec_driver_sql("SELECT digest FROM tasknote_snapshots").scalar_one(), "keep")
        stamp(connection, DROP_CREATE_RECEIPTS)
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "0017 requires"):
            restart(schema_startup=policy)


def replay_core_index_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Check tags", "step": "Read the tagged ticket."})
    path = "/api/v1/tasks/T-1"
    original = board.call(owner, path).json["task"]["title"]
    indexes = (
        ("task_tags", "task_tags_by_tag", "tag, task_id"),
        ("worker_runs", "worker_runs_task", "task_id, id"),
        ("peer_asks", "peer_asks_source", "source_task_id, task_id"),
    )
    report = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS, "recognized_revision": DROP_CREATE_RECEIPTS}
    previous = {**report, "recorded_revision": GOAL_EVIDENCE, "recognized_revision": GOAL_EVIDENCE}
    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        stamp(connection, GOAL_EVIDENCE)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.begin() as connection:
        stamp(connection, GOAL_EVIDENCE)
        for _, name, _ in indexes:
            connection.exec_driver_sql(f"DROP INDEX {name}")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_core_indexes(config.attributes["connection"])
        raise RuntimeError("Interrupted core index migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted core index migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    with engine.connect() as connection:
        for table, name, _ in indexes:
            test.assertIsNone(migrations.index_definition(connection, table, name))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": DROP_CREATE_RECEIPTS})
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": DROP_CREATE_RECEIPTS})
    for policy in ("auto", "validate-only"):
        reader, _ = board.login(restart(schema_startup=policy), "Avery")
        test.assertEqual(board.call(reader, path).json["task"]["title"], original)
        test.assertEqual(migrate(engine), report)
    for table, name, columns in indexes:
        reversed_columns = ", ".join(reversed(columns.split(", ")))
        check_index(test, restart, engine, name, (
            f"CREATE INDEX {name} ON {table} ({reversed_columns})",
            f"CREATE UNIQUE INDEX {name} ON {table} ({columns})",
            f"CREATE INDEX {name} ON {table} ({columns}) WHERE task_id > 0",
        ), table=table, previous=previous)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_goal_occurrence")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_goal_occurrence index"):
            restart(schema_startup=policy)


def replay_goal_evidence_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Review the sample"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
    with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
        board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "Original ticket Review.",
            "assessment": {"status": "on_track", "reason": "The original check passed.", "next_action": "Continue."},
        })
    path = "/api/v1/tasks/T-1/goal"
    original = board.call(owner, path).json["assessment"]
    test.assertIsNotNone(original)
    revision = DROP_CREATE_RECEIPTS
    report = {"target_revision": revision, "recorded_revision": revision, "recognized_revision": revision}
    previous = {**report, "recorded_revision": WORKER_START, "recognized_revision": WORKER_START}
    names = ("events_goal_occurrence", "events_goal_assessment")
    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        stamp(connection, WORKER_START)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": revision})
    with engine.begin() as connection:
        stamp(connection, WORKER_START)
        for name in names:
            connection.exec_driver_sql(f"DROP INDEX {name}")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_goal_evidence_indexes(config.attributes["connection"])
        raise RuntimeError("Interrupted Goal evidence migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted Goal evidence migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    with engine.connect() as connection:
        for name in names:
            test.assertIsNone(migrations.index_definition(connection, "events", name))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    for policy in ("auto", "validate-only"):
        reader, _ = board.login(restart(schema_startup=policy), "Avery")
        test.assertEqual(board.call(reader, path).json["assessment"], original)
        test.assertEqual(migrate(engine), report)
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": revision})

    for name in names:
        with engine.connect() as connection:
            definition = migrations.index_definition(connection, "events", name)
        prefix = "" if engine.dialect.name == "sqlite" else f"CREATE INDEX {name} ON events USING "
        check_index(test, restart, engine, name, (
            f"CREATE INDEX {name} ON events (task_id, actor, id) WHERE action = 'log'",
            prefix + definition.replace("'log'", "'done'"),
        ), previous=previous)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_task_worker_start")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_task_worker_start index"):
            restart(schema_startup=policy)


def replay_worker_start_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Keep this ticket", "step": "Read the worker receipt."})
    board.action(owner, "delegate", {"id": "T-1", "worker": owner_id, "role": "build", "brief": "Run the fixture."})
    start = {"run": "W-1", "transition": "start", "handle": "fixture-worker", "subagent": True}
    board.action(owner, "worker-handoff", start)
    workers = board.call(owner, "/api/v1/tasks/T-1").json["workers"]
    test.assertEqual(len(workers), 1)
    report = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS, "recognized_revision": DROP_CREATE_RECEIPTS}
    previous = {**report, "recorded_revision": BACKFILL_KEY, "recognized_revision": BACKFILL_KEY}

    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        stamp(connection, BACKFILL_KEY)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.begin() as connection:
        stamp(connection, BACKFILL_KEY)
        connection.exec_driver_sql("DROP INDEX events_task_worker_start")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_worker_start_index(config.attributes["connection"])
        raise RuntimeError("Interrupted worker start migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted worker start migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    with engine.connect() as connection:
        test.assertIsNone(migrations.index_definition(connection, "events", "events_task_worker_start"))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": DROP_CREATE_RECEIPTS})
    for policy in ("auto", "validate-only"):
        reader, _ = board.login(restart(schema_startup=policy), "Avery")
        detail = board.call(reader, "/api/v1/tasks/T-1").json
        test.assertEqual(detail["workers"], workers)
        board.action(reader, "worker-handoff", start, status=409)
        test.assertEqual(migrate(engine), report)
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": DROP_CREATE_RECEIPTS})

    check_index(test, restart, engine, "events_task_worker_start", (
        "CREATE INDEX events_task_worker_start ON events (id, task_id)",
        "CREATE INDEX events_task_worker_start ON events (task_id, id)",
        "CREATE INDEX events_task_worker_start ON events (task_id, id) WHERE action = 'log'",
    ), previous=previous)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_backfill_key")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_backfill_key index"):
            restart(schema_startup=policy)


def replay_backfill_migration(test, board, restart, engine):
    owner, _ = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Preserve historical Activity", "step": "Check the receipt."})
    historical = {"id": "T-1", "kind": "checkpoint", "note": "Recovered evidence",
                  "occurred_at": "2025-06-01T00:00:00Z", "source_url": "https://example.test/evidence",
                  "request_key": "fixture:historical-receipt"}
    receipt = board.action(owner, "backfill-activity", historical)
    revision = DROP_CREATE_RECEIPTS
    report = {"target_revision": revision, "recorded_revision": revision, "recognized_revision": revision}
    previous = {**report, "recorded_revision": REPORT_INDEXES, "recognized_revision": REPORT_INDEXES}

    test.assertEqual(migrate(engine), report)
    with engine.begin() as connection:
        stamp(connection, REPORT_INDEXES)
    test.assertEqual(migrate(engine, apply=True), {**previous, "applied_revision": revision})
    with engine.begin() as connection:
        stamp(connection, REPORT_INDEXES)
        connection.exec_driver_sql("DROP INDEX events_backfill_key")
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")

    upgrade = command.upgrade

    def interrupt(config, target):
        upgrade(config, target)
        migrations.require_backfill_index(config.attributes["connection"])
        raise RuntimeError("Interrupted historical Activity index migration")

    with patch.object(command, "upgrade", side_effect=interrupt):
        with test.assertRaisesRegex(RuntimeError, "Interrupted historical Activity index migration"):
            restart()
    test.assertEqual(migrate(engine), previous)
    with engine.connect() as connection:
        test.assertIsNone(migrations.index_definition(connection, "events", "events_backfill_key", unique=True))
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    for policy in ("auto", "validate-only"):
        reader, _ = board.login(restart(schema_startup=policy), "Avery")
        test.assertEqual(board.action(reader, "backfill-activity", historical), receipt)
    test.assertEqual(restart(schema_operation="check"), report)
    test.assertEqual(restart(schema_operation="upgrade"), {**report, "applied_revision": revision})
    test.assertEqual(migrate(engine, apply=True), {**report, "applied_revision": revision})

    with engine.connect() as connection:
        count = connection.exec_driver_sql("SELECT COUNT(*) FROM events WHERE backfill").scalar()
        test.assertEqual(count, 1)

    expected = "CREATE UNIQUE INDEX events_backfill_key ON events (task_id, actor, backfill_key) WHERE backfill"
    check_index(test, restart, engine, "events_backfill_key", (
        expected.replace("UNIQUE ", ""), expected.replace("task_id, actor", "actor, task_id"),
        expected.replace("WHERE backfill", "WHERE NOT backfill"), expected.partition(" WHERE")[0],
    ), previous=previous)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_presence_time")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_presence_time index"):
            restart(schema_startup=policy)


def replay_relationship_successor(test, restart, engine):
    import tasks_relationships
    from tasks_storage import postgres_ddl

    restart()
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE task_relationships")
        for statement in tasks_relationships.SCHEMA:
            connection.exec_driver_sql(postgres_ddl(statement) if connection.dialect.name == "postgresql" else statement)
        connection.exec_driver_sql(
            "INSERT INTO task_relationships (id, source, target, kind) VALUES (42, 'task:1', 'task:2', 'supported_by')"
        )
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the expanded relationship kinds"):
            restart(schema_startup=policy)
    with engine.begin() as connection:
        connection.execute(text(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = :revision"),
                           {"revision": migrations.TASKS_DRI})
    restart()
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO task_relationships (source, target, kind) VALUES ('task:2', 'task:3', 'part_of')"
        )
    for policy in ("auto", "validate-only"):
        restart(schema_startup=policy)
        test.assertEqual(migrate(engine)["recorded_revision"], DROP_CREATE_RECEIPTS)
        with engine.connect() as connection:
            test.assertEqual(connection.exec_driver_sql(
                "SELECT kind FROM task_relationships WHERE id = 42").scalar(), "supported_by")
            test.assertEqual(connection.exec_driver_sql("SELECT count(*) FROM task_relationships").scalar(), 2)


def replay_tasks_dri_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    title = "Read the same ticket after the owner index migration"
    board.action(owner, "create-task", {"title": title, "step": "Check the saved ticket."})
    current = {"target_revision": DROP_CREATE_RECEIPTS, "recorded_revision": DROP_CREATE_RECEIPTS, "recognized_revision": DROP_CREATE_RECEIPTS}
    predecessor = {**current, "recorded_revision": EVENTS_TASK_CURRENT, "recognized_revision": EVENTS_TASK_CURRENT}
    test.assertEqual(migrate(engine), current)

    def index_exists():
        return any(index["name"] == "tasks_dri" for index in inspect(engine).get_indexes("tasks"))

    expected = "CREATE INDEX tasks_dri ON tasks (dri, id)"
    with engine.begin() as connection:
        stamp(connection, EVENTS_TASK_CURRENT)
        definition = migrations.index_definition(connection, "tasks", "tasks_dri")
    test.assertTrue(definition)
    test.assertEqual(migrate(engine), predecessor)
    with test.assertRaisesRegex(ValueError, "pending migrations"):
        restart(schema_startup="validate-only")
    test.assertEqual(migrate(engine, apply=True), {**predecessor, "applied_revision": DROP_CREATE_RECEIPTS})
    with engine.connect() as connection:
        test.assertEqual(migrations.index_definition(connection, "tasks", "tasks_dri"), definition)

    for policy in ("auto", "validate-only"):
        reader, signed_id = board.login(restart(schema_startup=policy), "Avery")
        ticket = board.action(reader, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((ticket["title"], ticket["dri"], signed_id), (title, owner_id, owner_id))
    test.assertEqual(restart(schema_operation="check"), current)
    test.assertEqual(restart(schema_operation="upgrade"), {**current, "applied_revision": DROP_CREATE_RECEIPTS})

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX tasks_dri")
    for apply in (False, True):
        with test.assertRaisesRegex(ValueError, "requires the exact tasks_dri index"):
            migrate(engine, apply=apply)
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact tasks_dri index"):
            restart(schema_startup=policy)
        test.assertFalse(index_exists())

    with engine.begin() as connection:
        stamp(connection, EVENTS_TASK_CURRENT)
    upgrade = command.upgrade

    def interrupt_after_upgrade(config, revision):
        upgrade(config, revision)
        migrations.require_tasks_dri_index(config.attributes["connection"])
        raise RuntimeError("Fictional owner index migration failure")

    with patch.object(command, "upgrade", side_effect=interrupt_after_upgrade):
        with test.assertRaisesRegex(RuntimeError, "Fictional owner index migration failure"):
            restart()
    test.assertFalse(index_exists())
    test.assertEqual(migrate(engine), predecessor)

    for definition in (
        "CREATE INDEX tasks_dri ON tasks (id, dri)",
        "CREATE INDEX tasks_dri ON tasks (dri, id) WHERE dri IS NOT NULL",
        "CREATE UNIQUE INDEX tasks_dri ON tasks (dri, id)",
    ):
        with engine.begin() as connection:
            connection.exec_driver_sql(definition)
            wrong_definition = migrations.index_definition(connection, "tasks", "tasks_dri")
        with test.assertRaisesRegex(ValueError, "requires the exact tasks_dri index"):
            migrate(engine, apply=True)
        with test.assertRaisesRegex(ValueError, "requires the exact tasks_dri index"):
            restart(schema_operation="upgrade")
        test.assertEqual(migrate(engine), predecessor)
        test.assertTrue(index_exists())
        with engine.begin() as connection:
            test.assertEqual(migrations.index_definition(connection, "tasks", "tasks_dri"), wrong_definition)
            connection.exec_driver_sql("DROP INDEX tasks_dri")

    for apply_upgrade in (lambda: migrate(engine, apply=True), lambda: restart(schema_operation="upgrade"), restart):
        test.assertFalse(index_exists())
        apply_upgrade()
        test.assertTrue(index_exists())
        test.assertEqual(migrate(engine), current)
        with engine.begin() as connection:
            stamp(connection, EVENTS_TASK_CURRENT)
            connection.exec_driver_sql("DROP INDEX tasks_dri")

    with engine.begin() as connection:
        connection.exec_driver_sql(expected)
        stamp(connection, DROP_CREATE_RECEIPTS)
        connection.exec_driver_sql("DROP INDEX events_task_current")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "requires the exact events_task_current index"):
            restart(schema_startup=policy)

    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX events_task_current ON events (task_id, id) "
                                   "WHERE action NOT IN ('source-event', 'log')")
        stamp(connection, "0008_unknown")
    for policy in ("auto", "validate-only"):
        with test.assertRaisesRegex(ValueError, "does not match the recognized schema"):
            restart(schema_startup=policy)


def reject_incompatible_profile_definition(test, engine, definition):
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE board_principals DROP COLUMN role")
        connection.exec_driver_sql(f"ALTER TABLE board_principals ADD COLUMN role {definition}")

    def profile_shape():
        return [
            (column["name"], str(column["type"]), column["nullable"], column["default"], column.get("computed"))
            for column in inspect(engine).get_columns("board_principals")
        ]

    before = profile_shape()
    for apply in (False, True):
        with test.assertRaisesRegex(ValueError, "unsupported.*role"):
            migrate(engine, apply=apply)
    with engine.connect() as connection:
        test.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                         DROP_CREATE_RECEIPTS)
    test.assertEqual(profile_shape(), before)


def replay_extension_migration(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    board.action(owner, "create-task", {"title": "Existing ticket", "step": "Keep the same owner."})
    core = migrate(engine)
    with TemporaryDirectory() as tmp:
        scripts = Path(tmp) / "fixture % catalog"
        versions = scripts / "versions"
        versions.mkdir(parents=True)
        copyfile(Path(migrations.__file__).with_name("migrations") / "env.py", scripts / "env.py")

        def revision(number, parent, body):
            path = versions / f"{number}.py"
            path.write_text(
                "from alembic import op\n"
                f"revision = {number!r}\ndown_revision = {parent!r}\n\n"
                f"def upgrade():\n{body}\n",
                encoding="utf-8",
            )
            return path

        revision("fixture_1", None, '''    from sqlalchemy import Column, Integer, MetaData, Table, Text
    from taskboard_server.migration_adapter import MigrationAdapter

    db = MigrationAdapter(op.get_bind())
    db.execute("CREATE TABLE fixture_catalog (entry TEXT NOT NULL)")
    metadata = MetaData()
    entries = Table("fixture_ids", metadata, Column("id", Integer, primary_key=True), Column("entry", Text))
    metadata.create_all(op.get_bind())
    entry = "One 'fictional' entry: 100%"
    entry_id = db.insert_id(entries.insert().values(entry=entry), entries.c.id)
    assert db.catalog().has_table("fixture_ids")
    assert db.execute("SELECT entry FROM fixture_ids WHERE id = :entry_id", {"entry_id": entry_id}).scalar_one() == entry
''')
        checked = migrate_extension(engine, "fixture", scripts)
        test.assertEqual((checked["recorded_revision"], checked["target_revision"]), (None, "fixture_1"))
        test.assertFalse(inspect(engine).has_table("fixture_catalog"))
        test.assertFalse(inspect(engine).has_table("fixture_ids"))
        test.assertFalse(inspect(engine).has_table("taskboard_ext_fixture_rev"))
        migrate_extension(engine, "fixture", scripts, apply=True)

        revision("fixture_2", "fixture_1", '    op.execute("INSERT INTO fixture_catalog VALUES (\'one\')")')
        failure = revision(
            "fixture_3", "fixture_2",
            '    op.execute("ALTER TABLE fixture_catalog ADD COLUMN kind TEXT")\n'
            '    raise RuntimeError("Interrupted fictional migration")',
        )
        with test.assertRaisesRegex(RuntimeError, "Interrupted fictional migration"):
            migrate_extension(engine, "fixture", scripts, apply=True)
        with engine.connect() as connection:
            test.assertEqual(connection.exec_driver_sql("SELECT * FROM fixture_catalog").all(), [])
            test.assertEqual([c["name"] for c in inspect(connection).get_columns("fixture_catalog")], ["entry"])
        test.assertEqual(migrate_extension(engine, "fixture", scripts)["recorded_revision"], "fixture_1")
        failure.unlink()
        latest = revision(
            "fixture_3", "fixture_2",
            '    op.execute("ALTER TABLE fixture_catalog ADD COLUMN kind TEXT")\n'
            '    op.execute("UPDATE fixture_catalog SET kind = \'example\'")',
        )
        test.assertEqual(migrate_extension(engine, "fixture", scripts, apply=True)["applied_revision"], "fixture_3")
        test.assertEqual(migrate_extension(engine, "fixture", scripts, apply=True)["recorded_revision"], "fixture_3")
        test.assertIsNone(migrate_extension(engine, "second_fixture", scripts)["recorded_revision"])
        with test.assertRaisesRegex(ValueError, "lowercase extension name"):
            migrate_extension(engine, "bad.name", scripts)
        latest.unlink()
        with test.assertRaises(CommandError):
            migrate_extension(engine, "fixture", scripts)

        owner, signed_id = board.login(restart(), "Avery")
        task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual((task["title"], task["dri"], signed_id), ("Existing ticket", owner_id, owner_id))
        test.assertEqual(migrate(engine), core)
        with engine.connect() as connection:
            rows = connection.exec_driver_sql("SELECT entry, kind FROM fixture_catalog").all()
            test.assertEqual(rows, [("one", "example")])


class VersionedProfileMigrationTest(unittest.TestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.engine = create_engine(
            "sqlite+pysqlite://", creator=lambda: open_sqlite(self.board.database), poolclass=NullPool,
        )
        self.addCleanup(self.engine.dispose)

    def test_sqlite_validate_only_startup_requires_explicit_preparation(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, team_dri_project="T", **options)

        replay_validate_only_startup(self, self.board, restart, self.engine)

    def test_sqlite_startup_reports_lock_wait_and_locked_phases(self):
        self.board.app()
        ready = Event()
        attempting = Event()
        prepare_connection = migrations.prepare_connection
        migrate_records = tasks_service.knowledge_records.migrate_records

        def hold_writer():
            with closing(open_sqlite(self.board.database)) as incumbent:
                incumbent.execute("BEGIN IMMEDIATE")
                ready.set()
                self.assertTrue(attempting.wait(5))
                sleep(0.06)
                incumbent.commit()

        def begin(connection, **options):
            attempting.set()
            prepare_connection(connection, **options)

        def delayed_knowledge(db):
            sleep(0.03)
            migrate_records(db)

        with ThreadPoolExecutor(max_workers=1) as worker:
            incumbent = worker.submit(hold_writer)
            try:
                self.assertTrue(ready.wait(5))
                with patch.object(migrations, "prepare_connection", side_effect=begin), patch.object(
                    tasks_service.knowledge_records, "migrate_records", side_effect=delayed_knowledge,
                ), self.assertLogs("tasks_service", level="WARNING") as logs:
                    self.board.app()
            finally:
                attempting.set()
            incumbent.result()

        record = self.startup_record(logs)
        self.assertEqual(record.pop("outcome"), "committed")
        self.assertEqual(set(record), {
            "open_ms", "begin_wait_ms", "prepare_ms", "ledger_schema_ms", "goal_migration_ms",
            "knowledge_migration_ms", "peer_title_refresh_ms", "revision_ms", "alembic_ms", "commit_ms", "locked_ms",
        })
        self.assertGreaterEqual(record["begin_wait_ms"], 55)
        self.assertGreaterEqual(record["knowledge_migration_ms"], 25)
        self.assertGreaterEqual(record["prepare_ms"], record["knowledge_migration_ms"])
        self.assertGreaterEqual(record["locked_ms"], record["prepare_ms"])
        for duration in record.values():
            self.assertGreaterEqual(duration, 0)

    def test_sqlite_startup_counts_failed_settings_bootstrap_as_locked(self):
        with patch.object(migrations, "perf_counter_ns", return_value=0) as clock:
            def fail_bootstrap(connection, *, snapshot_import=False):
                clock.return_value = 40_000_000
                raise ValueError("invalid settings")

            with (
                patch.object(migrations, "bootstrap_settings", side_effect=fail_bootstrap),
                self.assertLogs("tasks_service", level="WARNING") as logs,
                self.assertRaisesRegex(ValueError, "invalid settings"),
            ):
                self.board.app()

        record = self.startup_record(logs)
        self.assertEqual(record["outcome"], "failed")
        self.assertEqual(record["begin_wait_ms"], 0)
        self.assertEqual(record["locked_ms"], 40)
        self.assertIn("rollback_close_ms", record)

    def test_sqlite_startup_reports_failed_preparation_after_rollback(self):
        self.board.app()
        sentinel = "private fixture data"

        def fail_knowledge(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES ('fixture_failure', ?)", (sentinel,))
            raise RuntimeError(sentinel)

        with patch.object(tasks_service.knowledge_records, "migrate_records", side_effect=fail_knowledge), \
             self.assertLogs("tasks_service", level="WARNING") as logs, self.assertRaisesRegex(RuntimeError, sentinel):
            self.board.app()

        record = self.startup_record(logs)
        self.assertEqual(record.pop("outcome"), "failed")
        self.assertEqual(set(record), {
            "open_ms", "begin_wait_ms", "ledger_schema_ms", "goal_migration_ms", "knowledge_migration_ms",
            "prepare_ms", "rollback_close_ms", "locked_ms",
        })
        self.assertGreaterEqual(record["locked_ms"], record["rollback_close_ms"])
        self.assertNotIn(sentinel, logs.output[0])
        self.assertNotIn(str(self.board.database), logs.output[0])
        with closing(open_sqlite(self.board.database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertIsNone(writer.execute("SELECT value FROM board_settings WHERE key = 'fixture_failure'").fetchone())

    def startup_record(self, logs):
        self.assertEqual(len(logs.records), 1)
        marker, payload = logs.records[0].getMessage().split(" ", 1)
        self.assertEqual(marker, "TASKBOARD_SQLITE_STARTUP")
        return json.loads(payload)

    def test_sqlite_upgrade_and_failed_revision_preserve_existing_records(self):
        def restart():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        replay_versioned_profiles(self, self.board, restart(), restart, self.engine)

    def test_sqlite_extension_revision_chain_preserves_core_and_rolls_back_failure(self):
        def restart():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app()

        replay_extension_migration(self, self.board, restart, self.engine)

    def test_sqlite_rollback_accepts_only_the_known_additive_schema(self):
        def restart():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        replay_additive_rollback(self, self.board, restart, self.engine)

    def test_sqlite_current_events_index_is_installed_and_verified_by_migration(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_events_index_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_the_exact_events_action_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_events_action_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_the_ticket_history_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_events_task_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_report_indexes(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_report_index_migration(self, self.board, restart, self.engine)

    def test_only_unversioned_sqlite_bootstrap_installs_snapshots_and_event_indexes(self):
        import sqlite3
        import tasks_core

        for versioned in (False, True):
            with self.subTest(versioned=versioned), closing(sqlite3.connect(":memory:")) as db:
                db.row_factory = sqlite3.Row
                tasks_core.ensure_schema(db, versioned=versioned)
                self.assertEqual(bool(db.execute("PRAGMA table_info(recurring_review_retirements)").fetchall()), not versioned)
                self.assertEqual(bool(db.execute("PRAGMA table_info(task_tags)").fetchall()), not versioned)
                self.assertEqual(bool(db.execute("PRAGMA table_info(goal_watches)").fetchall()), not versioned)
                self.assertEqual(bool(db.execute("PRAGMA table_info(project_maintenance)").fetchall()), not versioned)
                names = {row["name"] for row in db.execute("PRAGMA index_list(events)")}
                self.assertEqual("events_backfill_key" in names, not versioned)
                self.assertEqual("events_task_worker_start" in names, not versioned)
                self.assertEqual(bool(db.execute("PRAGMA table_info(tasknote_snapshots)").fetchall()), not versioned)

    def test_missing_settings_on_pre_service_ticket_requires_operator_review(self):
        from argparse import Namespace
        from tasks_core import create_task_record, ensure_schema
        self.board.database.touch()

        with closing(open_sqlite(self.board.database)) as db, db:
            ensure_schema(db)
            create_task_record(db, Namespace(title="Old ticket", step="Keep", project="T",
                                             brief="", dri="Avery", by="Avery"), [])
        server = "00000000-0000-0000-0000-000000000001"
        subject = "00000000-0000-0000-0000-000000000002"

        def dump():
            with closing(open_sqlite(self.board.database)) as db:
                return list(db.iterdump())

        before = dump()
        for operation in (
            lambda: tasks_service.prepare(self.board.database, None, server),
            lambda: tasks_service.bind_owner(self.board.database, server, "agent", subject, "Avery"),
            lambda: tasks_service.import_assignee(self.board.database, "Avery", {}, None),
        ):
            with self.assertRaisesRegex(ValueError, "board_settings"):
                operation()
            self.assertEqual(dump(), before)

    def test_snapshot_requires_valid_settings_before_opening_destination(self):
        import tasks_storage_import

        self.board.seed_ticket("Bound ticket", dri="Avery", step="Keep its binding.")
        with closing(open_sqlite(self.board.database)) as db, db:
            binding = db.execute("SELECT value FROM board_settings WHERE key = 'raft_server_id'").fetchone()
            self.assertEqual(binding[0], fixture.SERVER)
            db.execute("DROP TABLE board_settings")

        for layout in (None, "key TEXT, value TEXT NOT NULL"):
            with self.subTest(layout=layout), patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                if layout:
                    with closing(open_sqlite(self.board.database)) as db, db:
                        db.execute(f"CREATE TABLE board_settings ({layout})")
                with self.assertRaisesRegex(ValueError, "board_settings"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()

    def test_rollouts_installed_inside_migration_before_service_finish(self):
        def prepare(db):
            tasks_service.prepare_ledger(db, None, None, initial_project=("T", "Taskboard"))

        self.board.database.touch()
        with self.assertRaisesRegex(RuntimeError, "abort after rollout setup"):
            with migrations.migration(self.engine, prepare=prepare, apply=True) as (connection, _):
                rollout_storage.require(connection)
                raise RuntimeError("abort after rollout setup")
        self.assertEqual(inspect(self.engine).get_table_names(), [])

        for _ in range(2):
            with migrations.migration(self.engine, prepare=prepare, apply=True) as (connection, _):
                rollout_storage.require(connection)

    def test_rollout_damage_stops_import_before_destination_setup(self):
        import tasks_storage_import

        self.board.app(portal_reader=True)
        for damage in ("ALTER TABLE ticket_rollouts DROP COLUMN outcome", "DROP TABLE ticket_rollouts"):
            with self.engine.begin() as db:
                db.exec_driver_sql(damage)
            with patch.object(tasks_storage_import, "prepare_postgres") as destination:
                with self.assertRaisesRegex(ValueError, "ticket_rollouts"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                destination.assert_not_called()

    def test_rollout_import_detects_changed_outcome_with_equal_counts(self):
        import sqlite3
        from types import SimpleNamespace
        from tasks_storage_import import copy_table

        with closing(sqlite3.connect(":memory:")) as source, closing(sqlite3.connect(":memory:")) as target:
            for db in (source, target):
                db.execute("CREATE TABLE ticket_rollouts (task_id INTEGER PRIMARY KEY, outcome TEXT)")
            source.execute("INSERT INTO ticket_rollouts VALUES (1, NULL), (2, 'Released')")
            target.execute("""
                CREATE TRIGGER lose_outcome AFTER INSERT ON ticket_rollouts
                BEGIN UPDATE ticket_rollouts SET outcome = NULL WHERE task_id = NEW.task_id; END
            """)
            destination = SimpleNamespace(execute=target.execute, columns=lambda table: {"task_id", "outcome"})
            with self.assertRaisesRegex(ValueError, "copied records did not match in ticket_rollouts"):
                copy_table(source, destination, "ticket_rollouts")

    def test_sqlite_settings_bootstrap(self):
        def prepare(server="fixture", **options):
            tasks_service.prepare(self.board.database, None, server, initial_project=("Z", "Sample"), **options)

        replay_settings_bootstrap(self, self.engine, prepare)

    def test_pre_priority_adoption_stops_if_events_can_already_record_merges(self):
        from taskboard_server.migrations.settings import CREATE_SETTINGS

        self.board.database.touch()
        with self.engine.begin() as connection:
            connection.exec_driver_sql(CREATE_SETTINGS)
            connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT)")
            connection.exec_driver_sql(checklist.CREATE)
            connection.exec_driver_sql(worker_runs.CREATE)
            connection.exec_driver_sql("""
                CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                     at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT, context TEXT)
            """)
            connection.exec_driver_sql(rollout_storage.CREATE)
        with self.assertRaisesRegex(ValueError, "merge_candidates.*verified backup"):
            self.board.app()
        self.assertFalse(inspect(self.engine).has_table("merge_candidates"))

    def test_sqlite_ask_rechecks_require_binary_keys(self):
        import sqlite3
        import tasks_storage_import
        from taskboard_server.migrations.ask_rechecks import RECHECK_TABLES

        self.board.app(portal_reader=True)
        for table, ddl in RECHECK_TABLES.items():
            for key in ("requester", "cue_key"):
                column = ddl.replace(f"{key} TEXT", f"{key} TEXT COLLATE NOCASE")
                primary = "PRIMARY KEY (requester, cue_key)"
                for damaged in (column, ddl.replace(primary, primary.replace(key, f"{key} COLLATE NOCASE")),
                                column.replace(primary, primary.replace(key, f"{key} COLLATE BINARY"))):
                    with self.subTest(ddl=damaged), patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                        with self.engine.begin() as connection:
                            connection.exec_driver_sql(f"DROP TABLE {table}")
                            connection.exec_driver_sql(damaged)
                        with self.assertRaisesRegex(ValueError, f"intact {table}"):
                            self.board.app(schema_startup="validate-only")
                        snapshot = self.board.database.with_name("rechecks.sqlite3")
                        with closing(open_sqlite(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db:
                            source.backup(db)
                        with self.assertRaisesRegex(ValueError, f"intact {table}"):
                            tasks_storage_import.import_snapshot(snapshot, "unused")
                        prepare.assert_not_called()
                        with self.engine.begin() as connection:
                            stamp(connection, migrations.WATCHED_FYI)
                        with self.assertRaisesRegex(ValueError, f"intact {table}"):
                            migrate(self.engine, apply=True)
                        with self.engine.begin() as connection:
                            connection.exec_driver_sql(f"DROP TABLE {table}")
                            connection.exec_driver_sql(ddl)
                            stamp(connection, migrations.RELEASE_WATCHES)

    def test_damaged_tag_snapshot_stops_before_destination_setup(self):
        import sqlite3
        import tasks_storage_import

        self.board.app(portal_reader=True)
        snapshot = self.board.database.with_name("task_tags.sqlite3")
        with closing(open_sqlite(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db:
            source.backup(db)
            db.execute("DROP TABLE task_tags")
        with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "intact task_tags"):
                tasks_storage_import.import_snapshot(snapshot, "unused")
            prepare.assert_not_called()

    def test_damaged_milestone_snapshot_stops_before_destination_setup(self):
        import sqlite3
        import tasks_storage_import

        self.board.app(portal_reader=True)
        snapshot = self.board.database.with_name("milestones.sqlite3")
        with closing(open_sqlite(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db:
            source.backup(db)
            db.execute("DROP TABLE milestones")
        with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "intact milestones"):
                tasks_storage_import.import_snapshot(snapshot, "unused")
            prepare.assert_not_called()

    def test_sqlite_task_tags(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_task_tags(self, self.board, restart, self.engine)

    def test_pre_priority_checklist_rollback_retry_and_rejection(self):
        from taskboard_server.migrations.settings import CREATE_SETTINGS

        def open_board():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        self.board.database.touch()
        with self.engine.begin() as db:
            db.exec_driver_sql(CREATE_SETTINGS)
            db.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT)")
            db.exec_driver_sql("""
                CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                     at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT)
            """)
            db.exec_driver_sql("INSERT INTO tasks VALUES (1, 'Existing work', 'Avery', '')")
            db.exec_driver_sql("""
                INSERT INTO events VALUES (1, 1, 'add', 'Avery', '2026-11-19T15:00:00Z', 'ready', 'Read.', NULL, '[]')
            """)
        def records():
            with self.engine.connect() as db:
                return (db.exec_driver_sql("SELECT id,title,dri,brief FROM tasks").all(),
                        db.exec_driver_sql("SELECT id,task_id,action,actor,at,state,note,waiting_on,links FROM events").all())

        original = records()
        install = checklist.install

        def abort(db, width):
            install(db, width)
            self.assertTrue(inspect(db).has_table("task_steps"))
            raise RuntimeError("stop after checklist")

        with patch.object(checklist, "install", abort), self.assertRaisesRegex(RuntimeError, "stop after checklist"):
            open_board()
        self.assertEqual(set(inspect(self.engine).get_table_names()), {"tasks", "events", "board_settings"})
        self.assertEqual(records(), original)
        open_board()
        open_board()
        self.assertEqual(records(), original)
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT * FROM notification_preferences").all(), [])
            db.exec_driver_sql("DROP TABLE task_steps")
        with self.assertRaisesRegex(ValueError, "task_steps"):
            open_board()
        self.assertFalse(inspect(self.engine).has_table("task_steps"))
        self.assertEqual(records(), original)

    def test_pre_priority_checklist_rejects_same_name_trigger_in_either_order(self):
        from taskboard_server.migrations.settings import CREATE_SETTINGS

        def snapshot():
            with self.engine.connect() as db:
                return (db.exec_driver_sql("SELECT * FROM sqlite_schema ORDER BY rowid").all(),
                        db.exec_driver_sql("SELECT * FROM board_settings").all(),
                        db.exec_driver_sql("SELECT * FROM tasks").all(),
                        db.exec_driver_sql("SELECT * FROM events").all())

        trigger = "CREATE TRIGGER tasks AFTER INSERT ON events BEGIN SELECT 1; END"
        table = "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT)"
        for first, second in ((trigger, table), (table, trigger)):
            with self.subTest(first=first):
                self.board.database = self.board.database.with_name(first.split()[1] + ".sqlite")
                self.board.database.touch()
                with self.engine.begin() as db:
                    db.exec_driver_sql(CREATE_SETTINGS)
                    db.exec_driver_sql("""
                        CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                             at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT)
                    """)
                    db.exec_driver_sql(first)
                    db.exec_driver_sql(second)
                    db.exec_driver_sql("INSERT INTO tasks VALUES (1, 'Existing work', 'Avery', '')")
                    db.exec_driver_sql("""
                        INSERT INTO events VALUES (1, 1, 'add', 'Avery', '2026-11-19T15:00:00Z',
                                                   'ready', 'Read.', NULL, '[]')
                    """)
                original = snapshot()
                self.board.provider = fixture.FixtureRaft()
                with patch.object(tasks_service, "prepare_ledger", wraps=tasks_service.prepare_ledger) as prepare:
                    with self.assertRaisesRegex(ValueError, "task_steps"):
                        self.board.app(portal_reader=True)
                    prepare.assert_not_called()
                self.assertEqual(snapshot(), original)

    def test_pre_priority_checklist_refuses_partial_and_later_shapes(self):
        from taskboard_server.migrations.settings import CREATE_SETTINGS

        for number, change in enumerate((
            "DROP TABLE tasks", "DROP TABLE events", "DROP TABLE board_settings",
            "ALTER TABLE tasks ADD COLUMN priority TEXT", "ALTER TABLE events ADD COLUMN context TEXT",
            "ALTER TABLE tasks RENAME COLUMN title TO name", "CREATE TABLE extra (id INTEGER)",
            "CREATE TABLE taskboard_schema_revision (version_num TEXT PRIMARY KEY)",
            "CREATE VIEW old_tasks AS SELECT * FROM tasks",
            "CREATE INDEX old_title ON tasks(title)",
            "CREATE INDEX other_event ON events(at)",
        )):
            with self.subTest(change=change):
                self.board.database = self.board.database.with_name(f"fixture-{number}.sqlite")
                self.board.database.touch()
                with self.engine.begin() as db:
                    db.exec_driver_sql(CREATE_SETTINGS)
                    db.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT)")
                    db.exec_driver_sql("""
                        CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                             at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT)
                    """)
                    db.exec_driver_sql(change)
                self.board.provider = fixture.FixtureRaft()
                with patch.object(tasks_service, "prepare_ledger") as prepare, self.assertRaises(ValueError):
                    self.board.app(portal_reader=True)
                prepare.assert_not_called()
                self.assertFalse(inspect(self.engine).has_table("task_steps"))

    def test_audited_preference_cannot_silently_revert_to_default(self):
        import tasks_storage_import

        default = self.board.provider.people["Sam"]["sub"]
        app = self.board.app(portal_reader=True, creation_default_subject=default)
        client, _ = self.board.login(app, "Sam")
        path = "/api/v1/notifications/preferences"
        self.assertTrue(self.board.call(client, path).json["task_creations"])
        self.assertFalse(self.board.call(client, path, method="POST", json={"task_creations": False})
                         .json["task_creations"])
        with self.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("DELETE FROM notification_preferences WHERE task_creations=0").rowcount, 1)
        for loss in ("row", "table"):
            if loss == "table":
                with self.engine.begin() as db:
                    db.exec_driver_sql("DROP TABLE notification_preferences")
            with self.subTest(loss=loss):
                with patch.object(migrations, "bootstrap_writer") as writer:
                    for options in ({}, {}, {"schema_startup": "validate-only"}, {"schema_operation": "upgrade"}):
                        self.board.provider = fixture.FixtureRaft()
                        with self.assertRaisesRegex(ValueError, "notification_preferences"):
                            self.board.app(portal_reader=True, **options)
                    writer.assert_not_called()
                with patch.object(tasks_storage_import, "prepare_postgres") as destination:
                    with self.assertRaisesRegex(ValueError, "notification_preferences"):
                        tasks_storage_import.import_snapshot(self.board.database, "unused")
                    destination.assert_not_called()

    def test_unrelated_audit_history_does_not_require_preferences(self):
        app = self.board.app(portal_reader=True)
        client, key = self.board.login(app, "Sam")
        self.board.call(client, "/api/v1/notifications/preferences", method="POST",
                        json={"task_creations": "invalid"}, status=400)
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP TABLE notification_preferences")
            operation = "set-notification-preferences"
            record = "notification_preferences"
            for event in (
                ("private", key, operation, record, "other"),
                ("private", "other", operation, record, key),
                ("operator", key, operation, record, key),
                ("private", key, operation, "other", key),
                ("private", key, "failed", record, key),
                ("private", "removed", operation, record, "removed"),
            ):
                db.exec_driver_sql("""
                    INSERT INTO audit_events (scope, actor, operation, record_type, record_id, at)
                    VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
                """, event)
        for _ in range(2):
            self.board.provider = fixture.FixtureRaft()
            self.board.app(portal_reader=True)

    def test_preferences_reject_damage_before_startup_or_import(self):
        import sqlite3
        import tasks_storage_import

        self.board.app(portal_reader=True)
        create = notification_preferences.CREATE
        for ddl, row in (
            ("CREATE TABLE notification_preferences (principal TEXT PRIMARY KEY)", None),
            (create.replace(" PRIMARY KEY", ""), None),
            (create.replace(" REFERENCES board_principals (ledger_key)", ""), None),
            (create.replace(" NOT NULL", ""), None),
            (create.replace("0, 1", "0, 1, 2"), None),
            (create, (None, 0)), (create, ("missing", 1)), (create, ("known", 2)),
        ):
            with self.subTest(ddl=ddl, row=row):
                with closing(sqlite3.connect(self.board.database)) as db, db:
                    db.execute("PRAGMA foreign_keys=OFF")
                    db.execute("PRAGMA ignore_check_constraints=ON")
                    db.execute("DROP TABLE IF EXISTS notification_preferences")
                    db.execute(ddl)
                    if row:
                        db.execute("INSERT OR IGNORE INTO board_principals (server_id, kind, subject, ledger_key)"
                                   " VALUES ('fixture', 'human', 'sample', 'known')")
                        db.execute("INSERT INTO notification_preferences VALUES (?, ?)", row)
                with patch.object(migrations, "bootstrap_writer") as writer:
                    for options in ({}, {"schema_startup": "validate-only"}, {"schema_operation": "upgrade"}):
                        self.board.provider = fixture.FixtureRaft()
                        with self.assertRaisesRegex(ValueError, "notification_preferences"):
                            self.board.app(portal_reader=True, **options)
                    writer.assert_not_called()
                with patch.object(tasks_storage_import, "prepare_postgres") as destination:
                    with self.assertRaisesRegex(ValueError, "notification_preferences"):
                        tasks_storage_import.import_snapshot(self.board.database, "unused")
                    destination.assert_not_called()

    def test_worker_damage_stops_before_startup_or_import_even_without_reviews(self):
        import tasks_storage_import

        self.board.app(portal_reader=True)
        for ddl in (None, worker_runs.CREATE.replace(" PRIMARY KEY", ""),
                    worker_runs.CREATE.replace(" REFERENCES tasks (id)", ""),
                    worker_runs.CREATE.replace("model TEXT,", "model INTEGER,"),
                    worker_runs.definition(worker_runs.LEGACY + worker_runs.METADATA[:1])):
            with self.subTest(ddl=ddl), self.engine.begin() as connection:
                connection.exec_driver_sql("DROP TABLE IF EXISTS worker_runs")
                if ddl:
                    connection.exec_driver_sql(ddl)
            with patch.object(migrations, "bootstrap_writer") as writer:
                for options in ({}, {"schema_startup": "validate-only"}, {"schema_operation": "upgrade"}):
                    self.board.provider = fixture.FixtureRaft()
                    with self.assertRaisesRegex(ValueError, "worker_runs"):
                        self.board.app(portal_reader=True, **options)
                writer.assert_not_called()
            with patch.object(tasks_storage_import, "prepare_postgres") as destination:
                with self.assertRaisesRegex(ValueError, "worker_runs"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                destination.assert_not_called()

    def test_watch_index_repair_checks_ownership_and_rolls_back(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        def indexes():
            return {item["name"] for item in inspect(self.engine).get_indexes("task_watches")}

        restart()
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX task_watches_watcher")
        for target in ("tasks (title)", "task_watches (task_id, watcher)"):
            with self.engine.begin() as connection:
                connection.exec_driver_sql(f"CREATE INDEX task_watches_watcher ON {target}")
            with patch.object(migrations, "bootstrap_settings") as prepare:
                with self.assertRaisesRegex(ValueError, "task_watches_watcher"):
                    restart(schema_operation="upgrade")
                prepare.assert_not_called()
            with self.engine.begin() as connection:
                connection.exec_driver_sql("DROP INDEX task_watches_watcher")
        for policy in ("auto", "validate-only"):
            with self.assertRaisesRegex(ValueError, "task_watches_watcher"):
                restart(schema_startup=policy)

        def abort(connection, *args):
            self.assertIn("task_watches_watcher", {item["name"] for item in inspect(connection).get_indexes("task_watches")})
            raise RuntimeError("after watch index")

        with patch.object(migrations, "schema_report", side_effect=abort):
            with self.assertRaisesRegex(RuntimeError, "after watch index"):
                restart(schema_operation="upgrade")
        self.assertNotIn("task_watches_watcher", indexes())
        restart(schema_operation="upgrade")
        restart(schema_startup="validate-only")
        self.assertIn("task_watches_watcher", indexes())

    def test_worker_metadata_requires_explicit_upgrade_and_rolls_back(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        restart()
        with self.engine.begin() as connection:
            for field in worker_runs.METADATA:
                connection.exec_driver_sql(f"ALTER TABLE worker_runs DROP COLUMN {field.split()[0]}")
        with self.assertRaisesRegex(ValueError, "Legacy worker_runs"):
            restart()
        install = worker_runs.install

        def abort(connection, width):
            install(connection, width)
            raise RuntimeError("after worker installation")

        with patch.object(worker_runs, "install", abort), self.assertRaisesRegex(RuntimeError, "after worker"):
            restart(schema_operation="upgrade")
        self.assertEqual(len(inspect(self.engine).get_columns("worker_runs")), 15)
        restart(schema_operation="upgrade")
        restart(schema_startup="validate-only")
        names = [column["name"] for column in inspect(self.engine).get_columns("worker_runs")]
        self.assertEqual(names, [field.split()[0] for field in worker_runs.LEGACY + worker_runs.METADATA])

    def test_missing_checklist_stops_startup_and_import_before_preparation(self):
        import tasks_storage_import

        self.board.app(portal_reader=True)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE task_steps")
        with patch.object(tasks_service, "prepare_ledger") as prepare:
            self.board.provider = fixture.FixtureRaft()
            with self.assertRaisesRegex(ValueError, "task_steps"):
                self.board.app(portal_reader=True)
            prepare.assert_not_called()
        self.assertFalse(inspect(self.engine).has_table("task_steps"))
        with patch.object(tasks_storage_import, "prepare_postgres") as destination:
            with self.assertRaisesRegex(ValueError, "task_steps"):
                tasks_storage_import.import_snapshot(self.board.database, "unused")
            destination.assert_not_called()

    def test_malformed_checklist_tokens_stop_before_writes(self):
        import tasks_storage_import

        self.board.app(portal_reader=True)
        for label in ("label TEXTNOT NULL", "labelTEXT NOT NULL"):
            with self.subTest(label=label), self.engine.begin() as connection:
                connection.exec_driver_sql("DROP TABLE task_steps")
                connection.exec_driver_sql(checklist.CREATE.replace("label TEXT NOT NULL", label))
            with patch.object(migrations, "bootstrap_writer") as writer:
                self.board.provider = fixture.FixtureRaft()
                with self.assertRaisesRegex(ValueError, "task_steps"):
                    self.board.app(portal_reader=True, schema_operation="upgrade")
                writer.assert_not_called()
            with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "task_steps"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()

    def test_checklist_upgrade_accepts_previous_release_order(self):
        self.board.app(portal_reader=True)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE task_steps")
            # Layout in 40ce9e3d. The next release appended the outcome fields.
            connection.exec_driver_sql("""
                CREATE TABLE task_steps (
                    task_id INTEGER NOT NULL REFERENCES tasks (id), position INTEGER NOT NULL,
                    label TEXT NOT NULL, checked INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT, started_by TEXT, completed_at TEXT, completed_by TEXT,
                    removed INTEGER NOT NULL DEFAULT 0 CHECK (removed IN (0, 1)),
                    PRIMARY KEY (task_id, position)
                )
            """)
        for options in ({"schema_operation": "upgrade"}, {}, {"schema_startup": "validate-only"}):
            self.board.provider = fixture.FixtureRaft()
            self.board.app(portal_reader=True, **options)
            names = [field["name"] for field in inspect(self.engine).get_columns("task_steps")]
            self.assertEqual(names[-4:], ["removed", "outcome", "resolved_at", "resolved_by"])

    def test_sqlite_missing_maintenance_stops_import_before_destination(self):
        import sqlite3
        import tasks_storage_import

        self.board.app(portal_reader=True)
        snapshot = self.board.database.with_name("maintenance.sqlite3")
        with closing(open_sqlite(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db:
            source.backup(db)
            db.execute("DROP TABLE project_maintenance")
        with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "intact project_maintenance"):
                tasks_storage_import.import_snapshot(snapshot, "unused")
            prepare.assert_not_called()

    def test_sqlite_project_maintenance(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_project_maintenance(self, restart, self.engine)

    def test_sqlite_milestones(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_milestones(self, self.board, restart, self.engine)

    def test_sqlite_ask_rechecks(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_ask_rechecks(self, self.board, restart, self.engine)

    def test_sqlite_decision_reminders(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_decision_reminders(self, self.board, restart, self.engine)

    def test_sqlite_retirements(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_retirements(self, self.board, restart, self.engine)

    def test_sqlite_merge_queue_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_merge_queue_index(self, self.board, restart, self.engine)

    def test_staged_portal_upgrade_to_head_then_read_only(self):
        import subprocess
        import sys

        database = self.board.database
        url = "https://example.test/tasks"
        tasks_service.prepare(database, url + "/", None, initial_project=("T", "Example"))
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE requester_reviews")
            connection.exec_driver_sql("DROP INDEX events_summary_owner")
            stamp(connection, migrations.REQUEST_TAGS)
        env = {"TASKS_PUBLIC_URL": url, "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE}
        command = [sys.executable, "-E", "-B", Path(__file__).resolve().parents[2] / "tools/migrate_database.py"]
        head = json.loads(subprocess.check_output([*command, "head"], env=env))["head"]
        args = ["--db", str(database), "--portal-reader"]
        result = subprocess.check_output([*command, *args, "--app-from", migrations.REQUEST_TAGS, "app-upgrade"], env=env)
        self.assertEqual(json.loads(result)["applied_revision"], head)
        with patch.dict(os.environ, env, clear=True), patch("socket.socket.bind", side_effect=AssertionError), \
                patch.object(tasks_service, "prepare", side_effect=AssertionError), redirect_stdout(StringIO()):
            self.assertEqual(migrations.main([*args, "app-upgrade"]), 0)

    def test_sqlite_portal_operator_without_toml(self):
        database = self.board.database
        url = "https://example.test/tasks"
        tasks_service.prepare(database, url + "/", None, initial_project=("T", "Example"))
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE github_release_watches")
            stamp(connection, migrations.ATTENTION_WAIT_LINKS)
        environment = {"TASKS_PUBLIC_URL": url, "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE}

        def run(operation, *extra, path=database, failure=None):
            output, errors = StringIO(), StringIO()
            args = ["--db", str(path), "--portal-reader", *extra, operation]
            with redirect_stdout(output), redirect_stderr(errors):
                if failure:
                    with self.assertRaises(SystemExit) as caught:
                        migrations.main(args)
                    self.assertNotEqual(caught.exception.code, 0)
                    self.assertIn(failure, errors.getvalue())
                    if failure in ("ledger is missing", "live_url"):
                        self.assertIn("Stop and verify the SQLite path and serving environment", errors.getvalue())
                        self.assertNotIn("taskboard-migrate --config", errors.getvalue())
                    return
                self.assertEqual(migrations.main(args), 0)
            return json.loads(output.getvalue())

        with patch.dict(os.environ, environment, clear=True), patch("socket.socket.bind", side_effect=AssertionError):
            with patch.object(tasks_service, "prepare", side_effect=AssertionError):
                self.assertEqual(run("check")["recorded_revision"], migrations.ATTENTION_WAIT_LINKS)
                with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit):
                    migrations.main(["--postgres", "--portal-reader", "upgrade"])
                self.assertIn("--config", errors.getvalue())
                absent = database.with_name("missing.sqlite3")
                run("upgrade", path=absent, failure="ledger is missing")
                self.assertFalse(absent.exists())
                run("upgrade", "--extension", "x", "--extension-scripts", ".", failure="extension")
                with patch.dict(os.environ, TASKS_SERVER_CONFIG="unexpected.toml"):
                    run("upgrade", failure="TASKS_SERVER_CONFIG")
                with patch.dict(os.environ, TASKS_PUBLIC_URL="https://wrong.test/tasks"):
                    run("upgrade", failure="live_url")
                with patch.dict(os.environ, TASKS_PORTAL_UPSTREAM_TOKEN=""):
                    run("upgrade", failure="TASKS_PORTAL_UPSTREAM_TOKEN")
                with patch.dict("sys.modules", tasks_revision_socket=None):
                    run("upgrade", failure="WebSocket extra")
                self.assertFalse(inspect(self.engine).has_table("github_release_watches"))
            self.assertEqual(run("upgrade")["applied_revision"], REFERENCE_LOOKUP)
            self.assertEqual(run("check")["recorded_revision"], REFERENCE_LOOKUP)
            self.assertTrue(inspect(self.engine).has_table("github_release_watches"))

    def test_portal_upgrade_checks_legacy_workers_before_preparation(self):
        url = "https://example.test/tasks"
        tasks_service.prepare(self.board.database, url + "/", None, initial_project=("T", "Fixture"))
        args = ["--db", str(self.board.database), "--portal-reader"]
        environment = {"TASKS_PUBLIC_URL": url, "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE}
        insert = """
            INSERT INTO worker_runs (task_id, worker, role, brief, effort, status, assigned_at)
            VALUES (1, 'Sam', 'review', 'Check', 'high', 'assigned', '2026-01-01')
        """
        with self.engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO tasks(id, title, dri, brief) VALUES (1, 'Keep', 'Avery', 'Check')")
            connection.exec_driver_sql(insert)
            connection.exec_driver_sql("""
                INSERT INTO peer_asks (task_id, source_task_id, requester, recipient, review_run_id)
                VALUES (1, 1, 'Avery', 'Sam', 1)
            """)

        def reject(operation, message):
            with patch.object(tasks_service, "prepare", side_effect=AssertionError), redirect_stderr(StringIO()) as errors:
                with self.assertRaises(SystemExit):
                    migrations.main([*args, operation])
                self.assertIn(message, errors.getvalue())

        install = worker_runs.install

        def abort(connection, width):
            install(connection, width)
            raise RuntimeError("after worker installation")

        with patch.dict(os.environ, environment, clear=True), redirect_stdout(StringIO()):
            for combined in (False, True):
                with self.subTest(combined=combined):
                    with self.engine.begin() as connection:
                        for field in worker_runs.METADATA:
                            connection.exec_driver_sql(f"ALTER TABLE worker_runs DROP COLUMN {field.split()[0]}")
                        if combined:
                            connection.exec_driver_sql("DROP TABLE task_steps")
                            connection.exec_driver_sql(checklist.CORE)
                    reject("check", checklist.LEGACY if combined else "Legacy worker_runs")
                    with patch.dict(os.environ, TASKS_PUBLIC_URL="https://wrong.test/tasks"):
                        reject("upgrade", "live_url")
                    with patch.object(worker_runs, "install", abort), redirect_stderr(StringIO()) as errors:
                        with self.assertRaises(SystemExit):
                            migrations.main([*args, "upgrade"])
                        self.assertIn("after worker installation", errors.getvalue())
                    self.assertEqual(len(inspect(self.engine).get_columns("worker_runs")), 15)
                    self.assertEqual(migrations.main([*args, "upgrade"]), 0)
                    self.assertEqual(migrations.main([*args, "check"]), 0)
                    with self.engine.connect() as connection:
                        self.assertEqual(connection.exec_driver_sql("SELECT review_run_id FROM peer_asks").all(), [(1,)])
                        self.assertEqual(connection.exec_driver_sql("SELECT id, model FROM worker_runs").all(), [(1, None)])
            with self.engine.begin() as connection:
                self.assertEqual(connection.exec_driver_sql(insert + " RETURNING id").scalar(), 2)
                connection.exec_driver_sql("ALTER TABLE worker_runs DROP COLUMN model")
            reject("upgrade", worker_runs.INVALID)

    def test_portal_upgrade_validates_historical_checklists_before_writing(self):
        url = "https://example.test/tasks"
        tasks_service.prepare(self.board.database, url + "/", None, initial_project=("T", "Fixture"))
        with self.engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO tasks(id, title, dri, brief) VALUES (1, 'Keep', 'Avery', 'Check')")
        args = ["--db", str(self.board.database), "--portal-reader"]
        environment = {"TASKS_PUBLIC_URL": url, "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE}

        def reject(operation, message):
            with patch.object(tasks_service, "prepare", side_effect=AssertionError), redirect_stderr(StringIO()) as errors:
                with self.assertRaises(SystemExit):
                    migrations.main([*args, operation])
                self.assertIn(message, errors.getvalue())

        with patch.dict(os.environ, environment, clear=True), redirect_stdout(StringIO()):
            for fields in (checklist.BASE, checklist.EIGHT, checklist.NINE):
                with self.subTest(width=len(fields)):
                    with self.engine.begin() as connection:
                        connection.exec_driver_sql("DROP TABLE task_steps")
                        connection.exec_driver_sql(checklist.definition(fields))
                        connection.exec_driver_sql(
                            "INSERT INTO task_steps(task_id, position, label, checked) VALUES (1, 1, 'Keep', 1)"
                        )
                    reject("check", checklist.LEGACY)
                    with patch.dict(os.environ, TASKS_PUBLIC_URL="https://wrong.test/tasks"):
                        reject("upgrade", "live_url")
                    self.assertEqual(migrations.main([*args, "upgrade"]), 0)
                    self.assertEqual(migrations.main([*args, "check"]), 0)
                    self.assertEqual(len(inspect(self.engine).get_columns("task_steps")), 12)
                    with self.engine.connect() as connection:
                        self.assertEqual(connection.exec_driver_sql(
                            "SELECT task_id, position, label, checked FROM task_steps"
                        ).all(), [(1, 1, "Keep", 1)])
            with self.engine.begin() as connection:
                connection.exec_driver_sql("ALTER TABLE task_steps ADD COLUMN unexpected TEXT")
            reject("upgrade", checklist.INVALID)

    def test_sqlite_stamped_intake_errors(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_stamped_intake_errors(self, restart, self.engine)

    def test_current_registry_loss_stops_before_wal_and_preparation(self):
        self.board.app(initial_project=("DEV", "Build"))
        with closing(open_sqlite(self.board.database)) as db:
            db.execute("DELETE FROM projects")
            db.commit()
            self.assertEqual(db.execute("PRAGMA journal_mode = DELETE").fetchone()[0], "delete")
        with patch.object(tasks_service, "prepare_ledger") as prepare:
            with self.assertRaisesRegex(ValueError, "Unknown default project"):
                tasks_service.prepare(self.board.database, None, None, initial_project=("DEV", "Replacement"))
            prepare.assert_not_called()
        with closing(open_sqlite(self.board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertIsNone(db.execute("SELECT 1 FROM projects").fetchone())

    def test_registry_rechecked_after_wal_before_legacy_seed(self):
        self.board.app(initial_project=("T", "Original"))
        self.board.seed_ticket("Example", dri="Avery", step="Verify history.")
        with closing(open_sqlite(self.board.database)) as db:
            db.execute("PRAGMA journal_mode = DELETE")
        lock = migrations.prepare_connection

        def lose_registry(connection, **options):
            with closing(open_sqlite(self.board.database)) as db, db:
                db.execute("DELETE FROM projects")
            lock(connection, **options)

        with patch.object(migrations, "prepare_connection", lose_registry):
            with self.assertRaisesRegex(ValueError, "Unknown default project"):
                tasks_service.prepare(self.board.database, None, None)
        with closing(open_sqlite(self.board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertIsNone(db.execute("SELECT 1 FROM projects").fetchone())

    def test_import_checks_current_registry_before_destination(self):
        import tasks_storage_import

        app = self.board.app(initial_project=("DEV", "Build"))
        owner, _ = self.board.login(app, "Avery")
        self.board.action(owner, "create-task", {"title": "Example", "step": "Check history."})
        for statement, error in (
            ("ALTER TABLE projects DROP COLUMN dri", "Missing projects columns"),
            ("DELETE FROM projects", "Unknown default project"),
            ("DELETE FROM board_settings WHERE key = 'default_project'", "Unknown default project"),
            ("UPDATE tasks SET project_prefix = 'LOST'", "Unknown ticket project"),
        ):
            with self.subTest(statement=statement):
                snapshot = self.board.database.with_name("registry.sqlite3")
                copyfile(self.board.database, snapshot)
                with closing(open_sqlite(snapshot)) as db, db:
                    db.execute(statement)
                before = snapshot.read_bytes()
                with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, error):
                        tasks_storage_import.import_snapshot(snapshot, "unused")
                    prepare.assert_not_called()
                self.assertEqual(before, snapshot.read_bytes())

    def test_import_refuses_missing_project_number_before_destination(self):
        import tasks_storage_import

        self.board.app()
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP INDEX task_project_number")
        before = self.board.database.read_bytes()
        with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "Missing task_project_number"):
                tasks_storage_import.import_snapshot(self.board.database, "unused")
            prepare.assert_not_called()
        self.assertEqual(before, self.board.database.read_bytes())

    def test_import_refuses_missing_relationship_pair_before_destination(self):
        import tasks_storage_import

        self.board.app()
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP INDEX task_relationships_pair")
        before = self.board.database.read_bytes()
        with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "Missing task_relationships_pair"):
                tasks_storage_import.import_snapshot(self.board.database, "unused")
            prepare.assert_not_called()
        self.assertEqual(before, self.board.database.read_bytes())

    def test_missing_intake_errors_stops_import_before_destination(self):
        self.check_missing_source_table_import("intake_errors")

    def test_missing_source_deliveries_stops_import_before_destination(self):
        self.check_missing_source_table_import("source_deliveries")

    def test_missing_link_exclusions_stops_import_before_destination(self):
        self.check_missing_source_table_import("task_link_exclusions")

    def test_current_revision_requires_wake_audit_and_reference_lookup(self):
        self.board.app()
        self.assertEqual(migrate(self.engine)["recorded_revision"], DROP_CREATE_RECEIPTS)
        import tasks_storage_import

        for layout in (None, "actor, operation, id, record_type", "operation, actor, id"):
            with self.subTest(layout=layout), self.engine.begin() as db:
                db.exec_driver_sql("DROP INDEX IF EXISTS audit_events_wake")
                if layout:
                    db.exec_driver_sql(f"CREATE INDEX audit_events_wake ON audit_events ({layout})")
            with self.assertRaisesRegex(ValueError, "audit_events_wake"):
                self.board.app()
            with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "audit_events_wake"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP INDEX audit_events_wake")
            db.exec_driver_sql("CREATE INDEX audit_events_wake ON audit_events (operation, actor, id, record_type)")
        self.board.app()
        self.assertEqual(migrate(self.engine, apply=True), {
            key: migrations.DROP_CREATE_RECEIPTS for key in (
                "recorded_revision", "recognized_revision", "target_revision", "applied_revision"
            )
        })
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP INDEX task_references_url")
        with self.assertRaisesRegex(ValueError, "reference"):
            self.board.app()

    def test_provisional_release_stamp_is_not_a_supported_revision(self):
        self.board.app()
        with self.engine.begin() as db:
            stamp(db, "offline_release_lookup")
        with self.assertRaisesRegex(ValueError, "recorded Taskboard revision"):
            self.board.app()

    def test_release_lookup_reader_retains_stamp_and_rejects_damage_before_preparation(self):
        import tasks_storage_import

        self.board.app()
        self.assertEqual(migrate(self.engine)["recorded_revision"], DROP_CREATE_RECEIPTS)
        self.board.app()
        self.assertEqual(migrate(self.engine, apply=True)["applied_revision"], migrations.DROP_CREATE_RECEIPTS)
        for layout in (None, "batch_id, task_id"):
            with self.subTest(layout=layout):
                with self.engine.begin() as db:
                    db.exec_driver_sql("DROP INDEX IF EXISTS release_tasks_by_task")
                    if layout:
                        db.exec_driver_sql(f"CREATE INDEX release_tasks_by_task ON release_tasks ({layout})")
                before = self.board.database.read_bytes()
                with self.assertRaisesRegex(ValueError, "release_tasks_by_task"):
                    self.board.app()
                with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "release_tasks_by_task"):
                        tasks_storage_import.import_snapshot(self.board.database, "unused")
                    prepare.assert_not_called()
                self.assertEqual(self.board.database.read_bytes(), before)

    def test_damaged_reference_lookup_stops_import_before_preparation(self):
        import tasks_storage_import

        self.board.seed_ticket("Keep the source", dri="Avery", step="Verify the lookup.")
        for statement in ("CREATE UNIQUE INDEX conflict ON task_references (url, label)",
                          "DROP INDEX task_references_url"):
            with self.engine.begin() as db:
                db.exec_driver_sql(statement)
            before = self.board.database.read_bytes()
            with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "reference.*snapshot"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
            self.assertEqual(self.board.database.read_bytes(), before)
            with self.engine.begin() as db:
                db.exec_driver_sql("DROP INDEX IF EXISTS conflict")

    def test_future_unknown_and_conflicting_snapshots_stop_before_preparation(self):
        import tasks_storage_import

        self.board.seed_ticket("Retain the source", dri="Avery", step="Check the revision.")
        for revision in ("offline_release_lookup", "0023_future", "0022_future", "0021_other", DROP_CREATE_RECEIPTS):
            with self.subTest(revision=revision):
                with self.engine.begin() as db:
                    stamp(db, revision)
                    if revision == DROP_CREATE_RECEIPTS:
                        db.exec_driver_sql(f"INSERT INTO {SCHEMA_REVISION_TABLE} VALUES ('0019_attention_wait_links')")
                before = self.board.database.read_bytes()
                with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "snapshot revision"):
                        tasks_storage_import.import_snapshot(self.board.database, "unused")
                    prepare.assert_not_called()
                self.assertEqual(self.board.database.read_bytes(), before)

    def test_missing_references_stops_import_before_destination(self):
        self.check_missing_source_table_import("task_references")

    def check_missing_source_table_import(self, table):
        import tasks_storage_import

        self.board.seed_ticket("Linked ticket", dri="Avery", step="Check the source.")
        with self.engine.begin() as db:
            db.exec_driver_sql(f"DROP TABLE {table}")
        for revision in (DROP_CREATE_RECEIPTS, migrations.REQUESTER_REVIEWS, migrations.SUMMARY_OWNER, migrations.TICKET_CREATES, migrations.RELEASE_LOOKUP, WAKE_AUDIT, REFERENCE_LOOKUP, migrations.RELEASE_WATCHES, migrations.ATTENTION_WAIT_LINKS):
            if revision in (migrations.REQUESTER_REVIEWS, migrations.SUMMARY_OWNER, migrations.TICKET_CREATES, migrations.RELEASE_LOOKUP, WAKE_AUDIT, REFERENCE_LOOKUP, migrations.RELEASE_WATCHES):
                with self.engine.begin() as db:
                    if revision == migrations.REQUESTER_REVIEWS:
                        db.exec_driver_sql(legacy_creates.TABLE)
                    stamp(db, revision)
            elif revision == migrations.ATTENTION_WAIT_LINKS:
                with self.engine.begin() as db:
                    db.exec_driver_sql("DROP TABLE github_release_watches")
                    stamp(db, revision)
            before = self.board.database.read_bytes()
            with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, f"{table}.*verified backup"):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
            self.assertEqual(self.board.database.read_bytes(), before)

    def test_sqlite_release_watch_migration(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_release_watch_migration(self, self.board, restart, self.engine)

    def test_sqlite_preserves_wait_links(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_wait_link_compatibility(self, self.board, restart, self.engine)

    def test_sqlite_upgrades_attention_requests(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_attention_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_tasknote_snapshots(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_snapshot_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_core_indexes(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_core_index_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_goal_evidence_indexes(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_goal_evidence_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_worker_start_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_worker_start_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_or_adopts_the_backfill_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_backfill_migration(self, self.board, restart, self.engine)

    def test_sqlite_installs_the_review_recipient_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_review_recipient_migration(self, self.board, restart, self.engine)

    def test_sqlite_preserves_the_relationship_successor(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_relationship_successor(self, restart, self.engine)

    def test_sqlite_installs_or_adopts_the_exact_tasks_dri_index(self):
        def restart(**options):
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True, **options)

        replay_tasks_dri_migration(self, self.board, restart, self.engine)

    def test_unrecognized_profile_layout_is_rejected_before_recording_baseline(self):
        self.board.app(portal_reader=True)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE board_principals ADD COLUMN short_role_extra TEXT")
        with self.assertRaisesRegex(ValueError, "unsupported layout"):
            migrate(self.engine, apply=True)
        with self.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                             DROP_CREATE_RECEIPTS)

    def test_sqlite_rejects_wrong_profile_column_type_without_changes(self):
        self.board.app(portal_reader=True)
        reject_incompatible_profile_definition(self, self.engine, "INTEGER")

    def test_sqlite_rejects_generated_profile_column_without_changes(self):
        self.board.app(portal_reader=True)
        reject_incompatible_profile_definition(self, self.engine, "TEXT GENERATED ALWAYS AS ('Fictional role') VIRTUAL")
