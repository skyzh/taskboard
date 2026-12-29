"""Exercise opt-in SQLite startup with independent synthetic expectations."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

import tasks_agent_usage
import tasks_codex_usage
import tasks_service
import tasks_revision_socket
import test_tasks_service as fixtures
from taskboard_server import personal_codex, retained_guard, runtime_stage_sample


class RetainedStartupTest(unittest.TestCase):
    def setUp(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        self.board = board
        folder = board.scratch / "sessions"
        self.files = [board.database, folder / "raft-sessions.sqlite3", folder / "raft-human-day-sessions.sqlite3"]
        self.options = dict(portal_reader=True, session_dir=folder, human_session_installation_id=fixtures.INSTALLATION)
        app = board.app(**self.options)
        client, _ = board.login(app, "Avery")
        board.action(client, "create-task", dict(title="Sample", step="Inspect"))
        with closing(sqlite3.connect(board.database)) as db, db:
            from taskboard_server.migrations import secondary_stores
            for table in reversed(secondary_stores.TABLES):
                db.execute(f"DROP TABLE {table}")
            db.execute("DROP TABLE ticket_create_receipts")
            db.execute("DROP TABLE requester_reviews")
            db.execute("DROP INDEX events_summary_owner")
            db.execute("UPDATE taskboard_schema_revision SET version_num='0024_request_tags'")
            tasks_service.push_schema.install(db, None)
            for statement in personal_codex.SCHEMA:
                db.execute(statement)
            # The retained catalog includes the original line break in these index definitions.
            for suffix in ("recipient_history", "ready_match", "goal_match"):
                name = "inbox_wake_members_" + suffix
                sql, = db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()
                db.execute(f"DROP INDEX {name}")
                db.execute(sql.replace(" ON ", "\n       ON "))
            layout = retained_guard.layout(db)
        self.assertIn(layout, retained_guard.LAYOUTS)
        profile = [fixtures.ORIGIN + fixtures.BASE, fixtures.SERVER, fixtures.RAFT_API_ORIGIN,
                   fixtures.CLIENT, fixtures.INSTALLATION, [], False, False, False]
        identities = [f"{p.stat().st_dev}:{p.stat().st_ino}" for p in self.files]
        self.binding = ",".join([*identities, layout, sha256(json.dumps(profile).encode()).hexdigest()])
        self.policy = board.scratch / "policy.json"
        self.policy.write_text(json.dumps(dict(
            admin=None, creation=None, roster=None, tailnet=None, codex=None, enrollments={}, merge=[],
            extensions={}, peer_reviews=[], coverage=[], decision_edits=False, local_reads=False,
            usage=False, queue=None, measurement=None,
        )))

    def start(self, **changes):
        return self.board.app(**self.options, validate_retained=self.binding, retained_policy=self.policy,
                              schema_startup="validate-only", **changes)

    def test_retained_session_layouts_are_paired_by_role(self):
        ledger, raft, human, current, profile = self.binding.split(",")
        for layout in retained_guard.LAYOUTS:
            binding = ",".join([ledger, raft, human, layout, profile])
            self.assertEqual(retained_guard.pins(binding, self.files[0], self.options),
                             [(raft, retained_guard.SESSION), (human, retained_guard.SESSION)])
        binding = ",".join([ledger, raft, human, retained_guard.WATCH_PROOF_LEDGER, profile])
        pins = retained_guard.pins(binding, self.files[0], self.options)
        self.assertEqual(pins, [(raft, retained_guard.WATCH_PROOF_RAFT), (human, retained_guard.SESSION)])
        with self.assertRaisesRegex(ValueError, "session layout"):
            retained_guard.check_session(self.files[1], *pins[0])
        retained_guard.check_session(self.files[2], *pins[1])
        with self.assertRaisesRegex(ValueError, "invalid binding"):
            retained_guard.pins(self.binding.replace(current, "0" * 64), self.files[0], self.options)

    def test_watch_proof_requires_exactly_one_revision_without_catalog_drift(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE taskboard_ext_release_proof_rev (version_num TEXT PRIMARY KEY)")
            layout = retained_guard.layout(db)
            for revisions in ((), ("wrong",), ("0001_watch_proof", "extra")):
                db.execute("DELETE FROM taskboard_ext_release_proof_rev")
                db.executemany("INSERT INTO taskboard_ext_release_proof_rev VALUES (?)", [(v,) for v in revisions])
                self.assertEqual(retained_guard.layout(db), layout)
                with self.assertRaisesRegex(ValueError, "release proof revision"):
                    retained_guard.check_watch_proof(db)
            db.execute("DELETE FROM taskboard_ext_release_proof_rev WHERE version_num='extra'")
            retained_guard.check_watch_proof(db)

    def snapshot(self):
        result = []
        for path in self.files:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                result.append(list(db.iterdump()))
        return result

    @patch.dict(os.environ, TASKS_REQUIRE_MEMBER_SCHEMA="main")
    def test_policy_precedes_history_and_sessions(self):
        subject = str(UUID(int=101))
        before = self.snapshot()
        for change in [
            dict(project_admin_subject=subject),
            dict(personal_codex_pilot=personal_codex.Pilot("T-1", subject)),
            dict(runtime_pilot=("T", subject)),
            dict(runtime_enrollments={"T": frozenset([subject])}),
            dict(github_merge_projects=["T"]),
        ]:
            with self.subTest(field=next(iter(change))), patch.object(sqlite3.dbapi2, "connect") as driver, \
                    patch.object(sqlite3, "connect") as direct:
                with self.assertRaisesRegex(ValueError, "policy mismatch"):
                    self.start(**change)
                driver.assert_not_called()
                direct.assert_not_called()
        self.assertEqual(before, self.snapshot())

    @patch.dict(os.environ, TASKS_REQUIRE_MEMBER_SCHEMA="main")
    def test_valid_history_preserves_ledger_and_sessions(self):
        before = self.snapshot()
        self.start()
        self.assertEqual(before, self.snapshot())

    @patch.dict(os.environ, TASKS_REQUIRE_MEMBER_SCHEMA="main")
    def test_matching_policy_still_requires_history(self):
        with closing(sqlite3.connect(self.board.database)) as db, db:
            db.execute("ALTER TABLE inbox_wake_members RENAME COLUMN receipt_ref TO invalid_receipt")
        before = self.snapshot()
        with patch.object(tasks_service, "RaftAuth") as login:
            with self.assertRaisesRegex(ValueError, "TASKS_REQUIRE_MEMBER_SCHEMA"):
                self.start()
            login.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def readers(self):
        viewer = self.board.provider.people["Sam"]["sub"]
        sources = {label: str(self.board.scratch / label) for label in ("Work", "Home")}
        agent = str(self.board.scratch / "agents")
        parsed = dict(
            agent_usage_snapshot=tasks_agent_usage.configuration({"TASKS_AGENT_USAGE_SNAPSHOT": agent}),
            codex_usage=tasks_codex_usage.configuration({
                "TASKS_CODEX_USAGE_VIEWER_SUBJECT": viewer, "TASKS_CODEX_USAGE_SOURCES": json.dumps(sources),
            }),
        )
        expected = dict(agent_usage_snapshot=agent,
                        codex_usage=dict(viewer_subject=viewer, sources=list(sources.items())))
        return parsed, expected

    @patch.dict(os.environ, TASKS_REQUIRE_MEMBER_SCHEMA="main")
    def test_retained_usage_readers_preserve_stores_and_allow_rotation(self):
        parsed, expected = self.readers()
        policy = json.loads(self.policy.read_bytes())
        before = self.snapshot()
        for names in (["agent_usage_snapshot"], ["codex_usage"], list(parsed)):
            with self.subTest(names=names):
                self.policy.write_text(json.dumps({**policy, **{key: expected[key] for key in names}}))
                app = self.start(**{key: parsed[key] for key in names})
                check = app.extensions["retained_policy_check"]
                check()
                for path in (parsed["agent_usage_snapshot"], parsed["codex_usage"].sources[0][1]):
                    temporary = path.with_suffix(".next")
                    temporary.write_text("rotated")
                    temporary.replace(path)
                check()
                self.assertEqual(before, self.snapshot())

    def test_usage_policy_drift_precedes_stores_even_on_replacement(self):
        parsed, expected = self.readers()
        policy = dict(json.loads(self.policy.read_bytes()), **expected)
        self.policy.write_text(json.dumps(policy))
        check = self.start(**parsed).extensions["retained_policy_check"]
        viewer = expected["codex_usage"]
        for change in (
            dict(agent_usage_snapshot="/another"), dict(usage=True),
            dict(codex_usage=dict(viewer, viewer_subject=str(UUID(int=82)))),
            dict(codex_usage=dict(viewer, sources=viewer["sources"][::-1])),
            dict(codex_usage=dict(viewer, sources=[("Work", "/another"), viewer["sources"][1]])),
        ):
            self.policy.write_text(json.dumps(dict(policy, **change)))
            with self.subTest(field=next(iter(change))), patch.object(sqlite3.dbapi2, "connect") as driver, \
                    patch.object(sqlite3, "connect") as direct:
                with self.assertRaisesRegex(ValueError, "policy mismatch"):
                    self.start(**parsed)
                with self.assertRaisesRegex(ValueError, "policy mismatch"):
                    check()
                driver.assert_not_called()
                direct.assert_not_called()

    def test_usage_reader_does_not_enable_upload(self):
        parsed, expected = self.readers()
        self.policy.write_text(json.dumps(dict(json.loads(self.policy.read_bytes()), **expected)))
        with self.assertRaisesRegex(ValueError, "unsupported policy feature"):
            self.start(**parsed, codex_snapshot_uploader=str(UUID(int=54)),
                       codex_snapshot_upload_sources=json.dumps({"Work": "/one", "Home": "/two"}))

    def test_worker_confirmation_follows_validation_and_precedes_jobs(self):
        app = self.start()
        jobs = unittest.mock.Mock()
        confirmed = unittest.mock.Mock(side_effect=RuntimeError("proof unavailable"))
        with patch.object(tasks_revision_socket.BaseApplication, "run", autospec=True) as launch:
            tasks_revision_socket.serve_revision_socket(
                app, SimpleNamespace(detach=lambda: 42), jobs=jobs,
                check_policy=app.extensions["retained_policy_check"], retained_worker_validated=confirmed,
            )
        cfg = launch.call_args.args[0].cfg
        for age in (1, 2):
            with self.assertRaisesRegex(RuntimeError, "proof unavailable"):
                cfg.post_worker_init(SimpleNamespace(age=age))
        self.assertEqual(confirmed.call_args_list, [unittest.mock.call(), unittest.mock.call()])
        self.policy.unlink()
        with self.assertRaisesRegex(ValueError, "invalid policy input"):
            cfg.post_worker_init(SimpleNamespace(age=3))
        self.assertEqual(confirmed.call_count, 2)
        jobs.running.assert_not_called()

    def test_confirmation_requires_retained_startup(self):
        with self.assertRaisesRegex(ValueError, "requires retained validation"):
            tasks_service.serve(self.board.database, "127.0.0.1", 8000, local_readonly=False,
                                retained_worker_validated=self.fail)

    def test_each_worker_reopens_policy_before_jobs(self):
        app = self.start()
        original = self.policy.read_bytes()
        before = self.snapshot()
        events = []

        @contextmanager
        def running():
            events.append("started")
            yield
            events.append("stopped")

        for jobs in (None, SimpleNamespace(running=running)):
            with self.subTest(jobs=bool(jobs)), patch.object(
                tasks_revision_socket.BaseApplication, "run", autospec=True,
            ) as launch:
                tasks_revision_socket.serve_revision_socket(
                    app, SimpleNamespace(detach=lambda: 42), jobs=jobs,
                    check_policy=app.extensions["retained_policy_check"],
                )
                cfg = launch.call_args.args[0].cfg
                for age in (1, 2):
                    worker = SimpleNamespace(age=age)
                    cfg.post_worker_init(worker)
                    cfg.worker_exit(None, worker)
                self.assertEqual(events, ["started", "stopped"] * 2 if jobs else [])
                events.clear()
                self.policy.write_text(json.dumps(dict(json.loads(original), decision_edits=True)))
                with self.assertRaisesRegex(ValueError, "policy mismatch"):
                    cfg.post_worker_init(SimpleNamespace(age=3))
                self.policy.unlink()
                with self.assertRaisesRegex(ValueError, "invalid policy input"):
                    cfg.post_worker_init(SimpleNamespace(age=4))
                self.assertEqual(events, [])
                self.policy.write_bytes(original)
        self.assertEqual(before, self.snapshot())

    @patch.dict(os.environ, TASKS_REQUIRE_MEMBER_SCHEMA="main")
    def test_replacement_rechecks_retained_stores_before_jobs(self):
        app = self.start()
        jobs = unittest.mock.Mock()
        with patch.object(tasks_revision_socket.BaseApplication, "run", autospec=True) as launch:
            tasks_revision_socket.serve_revision_socket(
                app, SimpleNamespace(detach=lambda: 42), jobs=jobs,
                check_policy=app.extensions["retained_policy_check"],
            )
        cfg = launch.call_args.args[0].cfg
        for path in self.files:
            with self.subTest(store=path.name):
                moved = path.with_suffix(".moved")
                path.rename(moved)
                try:
                    with self.assertRaises(ValueError):
                        cfg.post_worker_init(SimpleNamespace(age=2))
                finally:
                    moved.rename(path)
        with closing(sqlite3.connect(self.board.database)) as db:
            db.execute("DROP INDEX inbox_wake_members_ready_match")
            db.commit()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "schema drift"):
            cfg.post_worker_init(SimpleNamespace(age=3))
        jobs.running.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_ordinary_startup_still_accepts_admin_configuration(self):
        self.board.app(**self.options, project_admin_subject=str(UUID(int=102)))

    @patch.object(runtime_stage_sample, "claim_once")
    @patch.object(runtime_stage_sample, "configuration")
    def test_sampling_is_rejected_before_worker_configuration(self, configure, claim):
        for key in (runtime_stage_sample.CONFIG, runtime_stage_sample.REPORT_CONFIG):
            with self.subTest(key=key), patch.dict(os.environ, {key: "{}"}):
                with self.assertRaisesRegex(ValueError, "excludes worker sampling"):
                    tasks_service.serve(self.board.database, "127.0.0.1", 8000, local_readonly=False,
                                        portal_reader=True, websocket_revisions=True,
                                        validate_retained=self.binding, retained_policy=self.policy)
                configure.assert_not_called()
                claim.assert_not_called()
