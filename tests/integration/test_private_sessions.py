"""Private session parity across a SQLite host and independent PostgreSQL services."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from time import time
import unittest

from postgres_fixture import disposable_schema
from raft_sessions import DurableSessions, PrivateSessionStore, Session, session_digest
from tasks_storage import Postgres


class PrivateSessionsTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        if self.postgres_dsn:
            self.dsn = disposable_schema(self.postgres_dsn, self.addCleanup)
        else:
            self.restart()
        self.store = PrivateSessionStore(self.connection)
        self.now = time()
        self.session = Session("fixture", self.now + 3600.25, "member", "human")

    def restart(self):
        self.db = sqlite3.connect(self.root / "private.sqlite")
        self.addCleanup(self.db.close)

    def connection(self):
        return closing(Postgres(self.dsn)) if self.postgres_dsn else nullcontext(self.db)

    def test_no_tokens_on_board(self):
        with self.connection() as db:
            db.execute("CREATE TABLE tasks (id INTEGER)")
        with self.assertRaisesRegex(ValueError, "dedicated private"):
            self.store.initialize()

    def test_expiry_namespaces_rotation_and_revocation(self):
        self.store.initialize()
        first = DurableSessions(self.store, "fixed")
        first.replace(None, "one", self.session, self.now)
        if not self.postgres_dsn:
            self.db.close()
            self.restart()
        peer = PrivateSessionStore(self.connection)
        peer.initialize()
        second = DurableSessions(peer, "fixed")
        self.assertEqual(second.get("one", self.session.expires - 0.01), self.session)
        self.assertIsNone(second.get("one", self.session.expires))
        self.assertIsNone(DurableSessions(peer, "other").get("one", self.now))
        for filename in ("raft-human-day-sessions.sqlite3", "oidc-sessions.sqlite3", "external-sessions.sqlite3"):
            self.assertIsNone(DurableSessions(peer, "fixed", filename=filename).get("one", self.now))
        market = DurableSessions(peer, "fixed", marketplace=True)
        self.assertIsNone(market.get("one", self.now))
        remote = Session("market", self.session.expires, "peer", "agent", "server")
        market.replace(None, "one", remote, self.now)
        second.replace("one", "two", self.session, self.now)
        self.assertIsNone(first.get("one", self.now))
        self.assertEqual(market.get("one", self.now), remote)
        first.discard_digest(session_digest("two"))
        self.assertIsNone(second.get("two", self.now))
        if self.postgres_dsn:
            self.assertEqual(list(self.root.iterdir()), [])

    def test_import_once_and_never_restore_revoked_session(self):
        self.store.initialize()
        source = self.root / "legacy"
        original = DurableSessions(source, "fixed")
        original.replace(None, "old", self.session, self.now)
        if self.postgres_dsn:
            ready = Barrier(2)

            def import_once(_):
                ready.wait(timeout=5)
                return PrivateSessionStore(self.connection).import_legacy(source)

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(import_once, range(2))), [0, 1])
        else:
            self.assertEqual(self.store.import_legacy(source), 1)
        migrated = DurableSessions(self.store, "fixed")
        self.assertEqual(migrated.get("old", self.now), self.session)
        migrated.discard("old")
        self.assertEqual(self.store.import_legacy(source), 0)
        self.assertIsNone(migrated.get("old", self.now))
        with self.assertRaisesRegex(ValueError, "different session file"):
            self.store.import_legacy(self.root / "other")
        self.assertEqual(original.get("old", self.now), self.session)

    def test_conflict_rolls_back_import_and_rejects_public_source(self):
        self.store.initialize()
        source = self.root / "legacy"
        original = DurableSessions(source, "fixed")
        original.replace(None, "first", self.session, self.now)
        original.replace(None, "existing", self.session, self.now)
        target = DurableSessions(self.store, "fixed")
        target.replace(None, "existing", self.session, self.now)
        original.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owned"):
            self.store.import_legacy(source)
        original.path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.store.import_legacy(source)
        self.assertIsNone(target.get("first", self.now))
        self.assertEqual(target.get("existing", self.now), self.session)

    def test_browser_logout_propagates_to_other_service(self):
        import test_tasks_service as fixture
        from urllib.parse import urlsplit

        self.store.initialize()
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        first = board.app(portal_reader=True, session_dir=self.store)
        client, actor = board.login(first, "Sam")
        second = board.app(portal_reader=True, session_dir=PrivateSessionStore(self.connection))
        peer = second.test_client()
        where = {"domain": urlsplit(fixture.ORIGIN).hostname, "path": fixture.BASE + "/"}
        cookie = client.get_cookie("raft_board_session", **where)
        peer.set_cookie("raft_board_session", cookie.value, **where)
        self.assertEqual(board.call(peer, "/api/v1/session").json["actor"]["id"], actor)
        board.call(peer, "/auth/logout", method="POST", headers={"Origin": fixture.ORIGIN}, status=204)
        self.assertEqual(board.call(client, "/api/v1/session").json["actor"]["kind"], "portal")
        if self.postgres_dsn:
            self.assertEqual(list(self.root.iterdir()), [])

    def runtime_settings(self):
        from taskboard_server import private_runtime as runtime

        if self.postgres_dsn:
            return {runtime.DSN: self.dsn}
        path = self.root / "login.sqlite"
        path.touch(mode=0o600)
        return {runtime.FILE: str(path)}

    def assert_closed(self, store):
        if self.postgres_dsn:
            from psycopg_pool import PoolClosed
            error = PoolClosed
        else:
            error = sqlite3.ProgrammingError
        with self.assertRaises(error):
            with store.connection() as db:
                db.execute("SELECT 1")

    def test_offline_cutover_and_shutdown(self):
        from contextlib import ExitStack
        import os
        from unittest.mock import patch
        from taskboard_server import private_runtime as runtime

        settings = self.runtime_settings()
        source = self.root / "legacy"
        DurableSessions(source, "fixed").replace(None, "one", self.session, self.now)
        config = {"session_dir": str(source)}

        def start(stack, environment):
            runtime.configure(stack, environment, config, None, marketplace=False,
                              database=None, postgres_dsn=self.postgres_dsn, retained=False)

        with ExitStack() as stack:
            start(stack, {})
            self.assertEqual(config["session_dir"], str(source))
            with self.assertRaisesRegex(ValueError, "Initialize"):
                start(stack, settings)
        with ExitStack() as stack, self.assertRaisesRegex(ValueError, "separate"):
            runtime.configure(stack, settings, config, None, marketplace=False,
                              database=settings.get(runtime.FILE), postgres_dsn=settings.get(runtime.DSN), retained=False)
        with runtime.private_store(settings) as store:
            store.initialize()
        with ExitStack() as stack, self.assertRaisesRegex(ValueError, "Import"):
            start(stack, settings)
        with patch.dict(os.environ, settings, clear=True), patch(
            "sys.argv", ["private_runtime", "--directory", str(source), "--import-provider", "raft"],
        ):
            runtime.main()
        with ExitStack() as stack:
            start(stack, settings)
            sessions = DurableSessions(config["session_dir"], "fixed")
            with ThreadPoolExecutor(1) as pool:
                self.assertEqual(pool.submit(sessions.get, "one", self.now).result(), self.session)
            sessions.discard("one")
        self.assert_closed(config["session_dir"])
        config["session_dir"] = str(source)
        with ExitStack() as stack:
            start(stack, settings)
            self.assertIsNone(DurableSessions(config["session_dir"], "fixed").get("one", self.now))
        self.assertEqual(DurableSessions(source, "fixed").get("one", self.now), self.session)

    def test_serve_uses_separate_store_and_closes_on_startup_failure(self):
        import os
        from unittest.mock import patch
        from taskboard_server import private_runtime as runtime
        import tasks_service

        settings = self.runtime_settings()
        with runtime.private_store(settings) as store:
            store.initialize()
        (self.root / "index.html").touch()
        environment = {
            **settings, "TASKS_PUBLIC_URL": "https://example.test/tasks",
            "TASKS_PORTAL_UPSTREAM_TOKEN": "fixture", "TASKS_RAFT_CLIENT_ID": "fixture",
            "TASKS_RAFT_CLIENT_SECRET": "fixture", "TASKS_RAFT_SERVER_ID": "fixture",
        }
        with (patch.dict(os.environ, environment, clear=True), patch.object(tasks_service, "DIST", self.root),
              patch.object(tasks_service.socket, "socket"),
              patch.object(tasks_service, "create_app", side_effect=RuntimeError("startup stopped")) as create,
              self.assertRaisesRegex(RuntimeError, "startup stopped")):
            tasks_service.serve(None if self.postgres_dsn else self.root / "board.sqlite",
                                "127.0.0.1", 4397, local_readonly=False, postgres_dsn=self.postgres_dsn)
        private = create.call_args.kwargs["raft_config"]["session_dir"]
        self.assertIsInstance(private, PrivateSessionStore)
        self.assert_closed(private)

    def test_gunicorn_private_connections_open_only_in_workers(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from unittest.mock import patch

        from taskboard_server import private_runtime as runtime
        import tasks_revision_socket as socket

        settings = self.runtime_settings()
        with runtime.private_store(settings) as store:
            store.initialize()

        config = {}
        with ExitStack() as stack:
            if self.postgres_dsn:
                from taskboard_server import postgres_runtime
                pools = stack.enter_context(patch.object(
                    postgres_runtime, "ConnectionPool", wraps=postgres_runtime.ConnectionPool,
                ))
            worker_sessions = runtime.configure(
                stack, settings, config, None, marketplace=False, database=None,
                postgres_dsn=self.postgres_dsn, retained=False, forked=True,
            )
            private = config["session_dir"]
            sessions = DurableSessions(private, "fixed")
            with private.connection() as preflight:
                preflight.execute("SELECT 1")
            if self.postgres_dsn:
                pools.assert_not_called()
                self.assertTrue(preflight.connection.closed)
            else:
                with self.assertRaises(sqlite3.ProgrammingError):
                    preflight.execute("SELECT 1")

            def failed_job():
                sessions.get("one", self.now)
                raise RuntimeError("job startup failed")

            for jobs in (None, SimpleNamespace(running=failed_job)):
                with patch.object(socket.BaseApplication, "run", autospec=True) as run:
                    socket.serve_revision_socket(
                        SimpleNamespace(extensions={}), SimpleNamespace(detach=lambda: 42),
                        private_worker=worker_sessions, jobs=jobs,
                    )
                    cfg = run.call_args.args[0].cfg
                worker = SimpleNamespace(age=1)
                if jobs:
                    with self.assertRaisesRegex(RuntimeError, "job startup failed"):
                        cfg.post_worker_init(worker)
                    self.assert_closed(private)
                    cfg.worker_exit(None, worker)
                    continue
                cfg.post_worker_init(worker)
                try:
                    if self.postgres_dsn:
                        pools.assert_called_once()
                        with ExitStack() as leases:
                            pids = {leases.enter_context(private.connection()).execute(
                                "SELECT pg_backend_pid()",
                            ).fetchone()[0] for _ in range(6)}
                            self.assertEqual(len(pids), 6)
                    sessions.replace(None, "one", self.session, self.now)
                    self.assertEqual(sessions.get("one", self.now), self.session)
                finally:
                    cfg.worker_exit(None, worker)
                self.assert_closed(private)
