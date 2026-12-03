"""Replay documented PostgreSQL deployment modes with signed disposable clients."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, BrokenBarrierError, Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
import unittest
from urllib.parse import urlsplit

from tools.checkout import ROOT, add_packages, add_tests

add_packages("client", "cli", "server")
add_tests()
sys.path.insert(0, str(ROOT / "tools/release"))

from compatibility_fixture import (
    LEGACY_TASK, MOUNT, expect, fixture_server, io_action, read_json, seed, verify_cli, verify_queue,
)
from postgres_fixture import disposable_schema
from release_compatibility import certificate
import test_tasks_oidc as oidc
import test_tasks_service as signed
from taskboard_server.postgres_runtime import PostgresRuntime
from tasks_service import create_app, set_oidc_member_on
from tasks_storage import Postgres, PostgresCommitUnknown, PostgresUnavailable
from werkzeug.serving import make_server


def run(*command, env=None, timeout=100):
    subprocess.run(command, cwd=ROOT, env=env, timeout=timeout, check=True)


class PostgresOIDC(oidc.OIDCTest):
    def setUp(self):
        self.dsn = disposable_schema(os.environ["TASKBOARD_TEST_POSTGRES_DSN"], self.addCleanup)
        super().setUp()

    def board(self, **options):
        options.setdefault("initial_project", ("T", "Tasks Board"))
        return create_app(None, public_url=oidc.PUBLIC, postgres_dsn=self.dsn,
                          portal_upstream_token=oidc.PORTAL["X-Portal-Upstream-Token"],
                          oidc_config=self.settings, **options)

    def member(self, subject, *, issuer=None, **options):
        with closing(Postgres(self.dsn)) as db:
            return set_oidc_member_on(db, issuer or self.provider.url, subject,
                                      **{"admitted": True, **options})

    def test_mounted_browser(self):
        dsn = disposable_schema(os.environ["TASKBOARD_TEST_POSTGRES_DSN"], self.addCleanup)
        # The browser page and its API context use independent connections.
        with make_server("127.0.0.1", 0, lambda env, start: [], ssl_context=certificate(self.root),
                         request_handler=oidc.Quiet, threaded=True) as server:
            origin = f"https://127.0.0.1:{server.server_port}"
            self.provider.callback = origin + MOUNT + "/auth/callback"
            server.app = create_app(
                None, public_url=origin + MOUNT, postgres_dsn=dsn, dist=ROOT / "web/dist",
                portal_upstream_token=oidc.PORTAL["X-Portal-Upstream-Token"],
                initial_project=("T", "Tasks Board"), oidc_config=self.settings,
            )
            run(sys.executable, "-B", ROOT / "tasks", "--postgres", "oidc-member", "admit",
                "--issuer", self.provider.url, "--subject", self.provider.subject,
                env={**os.environ, "TASKS_POSTGRES_DSN": dsn})
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                run("node", ROOT / "tools/ci/postgres_oidc_browser.mjs", origin,
                    os.environ["TASKBOARD_CI_PLAYWRIGHT"], env=os.environ, timeout=40)
            finally:
                server.shutdown()
                thread.join(timeout=5)


class PostgresRecovery(unittest.TestCase):
    call = signed.TasksServiceTest.call
    action = signed.TasksServiceTest.action
    login = signed.TasksServiceTest.login

    def setUp(self):
        self.dsn = disposable_schema(os.environ["TASKBOARD_TEST_POSTGRES_DSN"], self.addCleanup)
        self.runtime = PostgresRuntime(self.dsn)
        self.addCleanup(self.runtime.close)
        self.provider = signed.FixtureRaft()
        app = create_app(
            None, public_url=signed.ORIGIN + signed.BASE, initial_project=("T", "Fixture"),
            postgres_dsn=self.dsn, postgres_runtime=self.runtime, portal_upstream_token=signed.PORTAL_FIXTURE,
            raft_config={"api_origin": "https://fixture-raft.invalid", "server_id": signed.SERVER,
                         "client_id": signed.CLIENT, "client_secret": "synthetic-fixture-only",
                         "transport": self.provider},
        )
        self.owner, _ = self.login(app, "Avery")
        self.action(self.owner, "create-task", {"title": "Fictional recovery check", "step": "Start the fixture."})

    def terminate(self, pid):
        with closing(Postgres(self.dsn)) as admin:
            self.assertTrue(admin.execute("SELECT pg_terminate_backend(?)", (pid,)).fetchone()[0])

    def wait_for_session_end(self, pid):
        deadline = monotonic() + 5
        with closing(Postgres(self.dsn)) as observer:
            while observer.execute("SELECT 1 FROM pg_stat_activity WHERE pid = ?", (pid,)).fetchone():
                if monotonic() >= deadline:
                    self.fail("PostgreSQL did not end the idle session.")
                sleep(0.01)

    def test_idle_session_timeout_is_a_temporary_signed_read_failure(self):
        acquire = self.runtime.acquire

        def acquire_then_expire():
            db = acquire()
            db.execute("SET idle_session_timeout = '100ms'")
            self.wait_for_session_end(db.connection.info.backend_pid)
            return db

        with patch.object(self.runtime, "acquire", acquire_then_expire):
            response = self.call(self.owner, "/api/v1/raft/task", query_string={"id": "T-1"}, status=503)
            self.assertEqual(response.json["code"], "POSTGRES_UNAVAILABLE")
            self.assertEqual(response.headers.get("Retry-After"), "2")
        self.call(self.owner, "/readyz")
        self.assertEqual(self.action(self.owner, "task", query_string={"id": "T-1"})["task"]["title"],
                         "Fictional recovery check")

    def test_idle_transaction_timeout_does_not_replay_a_signed_write(self):
        note = "Record this once after the database returns."
        execute = Postgres.execute

        def expire_after_insert(db, statement, parameters=()):
            result = execute(db, statement, parameters)
            if "INSERT INTO events " in statement and note in parameters:
                execute(db, "SET LOCAL idle_in_transaction_session_timeout = '100ms'")
                self.wait_for_session_end(db.connection.info.backend_pid)
            return result

        with patch.object(Postgres, "execute", expire_after_insert):
            response = self.call(self.owner, "/api/v1/raft/record-activity", method="POST", status=503,
                                 json={"id": "T-1", "note": note})
            self.assertEqual(response.json["code"], "POSTGRES_WRITE_OUTCOME_UNKNOWN")
            self.assertNotIn("Retry-After", response.headers)

        def matching_notes():
            history = self.action(self.owner, "task-activity", query_string={"id": "T-1"})["items"]
            return sum(event["note"] == note for event in history)

        self.assertEqual(matching_notes(), 0)
        self.action(self.owner, "record-activity", {"id": "T-1", "note": note})
        self.assertEqual(matching_notes(), 1)

    def test_pool_replaces_a_dead_connection_and_bounds_leases(self):
        with closing(self.runtime.acquire()) as db:
            pid = db.connection.info.backend_pid
            maximum = int(db.execute("SHOW max_connections").fetchone()[0])
        self.assertEqual(self.runtime.pool.max_size, maximum)
        self.assertEqual(self.runtime.pool.max_waiting, 0)
        self.terminate(pid)
        self.action(self.owner, "task", query_string={"id": "T-1"})
        with ExitStack() as leases:
            backends = {
                leases.enter_context(closing(self.runtime.acquire())).connection.info.backend_pid
                for _ in range(6)
            }
            self.assertEqual(len(backends), 6)
            self.assertNotIn(pid, backends)
            self.runtime.pool.resize(1, 6)
            self.call(self.owner, "/healthz")
            unavailable = self.call(self.owner, "/readyz", status=503)
            self.assertEqual(unavailable.json["code"], "POSTGRES_UNAVAILABLE")
            self.assertEqual(unavailable.headers.get("Retry-After"), "2")
        with closing(self.runtime.acquire()) as db:
            self.assertIn(db.connection.info.backend_pid, backends)
        self.call(self.owner, "/readyz")
        self.action(self.owner, "record-activity", {"id": "T-1", "note": "The pool recovered."})

    def test_readiness_discards_an_open_connection_that_does_not_answer(self):
        from taskboard_server import postgres_runtime

        get_connection = self.runtime.pool.getconn
        attempted = []

        def checkout(**kwargs):
            connection = get_connection(**kwargs)
            attempted.append(connection)
            return connection

        with (
            patch.object(postgres_runtime, "PROBE_QUERY", b"SELECT pg_sleep(5)"),
            patch.object(self.runtime.pool, "getconn", checkout),
        ):
            started = monotonic()
            response = self.call(self.owner, "/readyz", status=503)
            elapsed = monotonic() - started
        self.assertEqual(response.json["code"], "POSTGRES_UNAVAILABLE")
        self.assertLess(elapsed, postgres_runtime.ACQUIRE_TIMEOUT + 0.75)
        self.assertTrue(attempted)
        self.assertTrue(all(connection.closed for connection in attempted))
        self.call(self.owner, "/healthz")
        self.call(self.owner, "/readyz")
        self.action(self.owner, "record-activity", {"id": "T-1", "note": "Recovery after a stalled probe."})

    def test_six_signed_reads_can_hold_connections_at_the_same_time(self):
        cookie = self.owner.get_cookie("raft_board_session", domain=urlsplit(signed.ORIGIN).hostname,
                                       path=signed.BASE + "/")
        clients = [self.owner.application.test_client() for _ in range(6)]
        for client in clients:
            client.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
        ready = Barrier(len(clients))
        acquire = self.runtime.acquire

        def acquire_together():
            db = acquire()
            try:
                ready.wait(timeout=5)
            except BrokenBarrierError:
                db.close()
                raise
            return db

        def read(client):
            return self.action(client, "task", query_string={"id": "T-1"})["task"]["title"]

        with patch.object(self.runtime, "acquire", acquire_together), ThreadPoolExecutor(max_workers=len(clients)) as workers:
            self.assertEqual(list(workers.map(read, clients)), ["Fictional recovery check"] * len(clients))

    def test_startup_rechecks_schema_after_a_lost_preparation_commit(self):
        import logging

        runtime = PostgresRuntime(self.dsn)
        self.addCleanup(runtime.close)
        attempts = []
        permit_recheck = Event()

        def prepare(dsn):
            if attempts:
                self.assertTrue(permit_recheck.wait(8))
            with closing(Postgres(dsn)) as db:
                prior = db.has_table("fixture_startup")
                with db.write():
                    db.execute("CREATE TABLE IF NOT EXISTS fixture_startup (id INTEGER)")
            attempts.append(prior)
            if len(attempts) == 1:
                raise PostgresCommitUnknown

        runtime.initialize(prepare, logging.getLogger(__name__))
        try:
            with self.assertRaises(PostgresUnavailable):
                runtime.acquire()
        finally:
            permit_recheck.set()
        self.assertTrue(runtime.initialized.wait(8))
        with closing(runtime.acquire()) as db:
            self.assertTrue(db.has_table("fixture_startup"))
        self.assertEqual(attempts, [False, True])

    def test_interrupted_signed_writes_are_never_replayed(self):
        from psycopg import Connection, OperationalError

        failed = "The database interrupted the uncommitted activity."
        uncertain = "The client did not receive the commit result."
        original_execute = Postgres.execute
        original_transaction = Connection.transaction
        pending = set()

        def execute(db, statement, parameters=()):
            result = original_execute(db, statement, parameters)
            if "INSERT INTO events " in statement and failed in parameters:
                self.terminate(db.connection.info.backend_pid)
            if "INSERT INTO events " in statement and uncertain in parameters:
                pending.add(db.connection)
            return result

        @contextmanager
        def transaction(connection, *args, **kwargs):
            with original_transaction(connection, *args, **kwargs):
                yield
            if connection in pending:
                pending.remove(connection)
                connection.close()
                raise OperationalError("Fixture lost the reply after PostgreSQL committed.")

        with patch.object(Postgres, "execute", execute), patch.object(Connection, "transaction", transaction):
            for note in (failed, uncertain):
                response = self.call(self.owner, "/api/v1/raft/record-activity", method="POST", status=503,
                                     json={"id": "T-1", "note": note})
                self.assertEqual(response.json["code"], "POSTGRES_WRITE_OUTCOME_UNKNOWN")
                self.assertNotIn("Retry-After", response.headers)
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")

        self.action(self.owner, "record-activity", {"id": "T-1", "note": "A new signed write works."})
        activity = self.action(self.owner, "task-activity", query_string={"id": "T-1"})["items"]
        notes = [event["note"] for event in activity]
        self.assertEqual(notes.count(failed), 0)
        self.assertEqual(notes.count(uncertain), 1)
        self.assertEqual(notes.count("A new signed write works."), 1)


def previous_clients(predecessor, dsn, scratch, playwright, browser):
    ticket = {"id": "T-2"}
    task_keys = ("id", "key", "title", "dri", "state", "note")
    event_keys = ("id", "action", "actor", "note", "details")
    tls = certificate(scratch)
    with fixture_server(sys.executable, predecessor, scratch / "old", *tls, postgres_dsn=dsn) as old:
        origin, cookie, database, _ = old
        actor = seed(sys.executable, predecessor, origin, cookie, database, postgres_dsn=dsn)
        before = io_action(origin, "task", cookie=cookie, query=ticket)["task"]
        older_history = io_action(origin, "task-activity", cookie=cookie, query=ticket)["items"]

    browser_files = sorted(path for path in (predecessor / "web/dist").rglob("*") if path.is_file())
    manifest = scratch / "SHA256SUMS"
    manifest.write_text("".join(f"{sha256(file.read_bytes()).hexdigest()}  {file.relative_to(predecessor)}\n"
                                for file in browser_files))
    html = sha256((predecessor / "web/dist/index.html").read_bytes()).hexdigest()
    # The production ledger binds its identity to one public URL across restarts.
    with fixture_server(sys.executable, ROOT, scratch / "current", *tls, browser=predecessor,
                        postgres_dsn=dsn, port=urlsplit(origin).port) as current:
        origin, cookie, _, environment = current
        expect(io_action(origin, "context", cookie=cookie)["actor"]["id"] == actor,
               "The PostgreSQL upgrade lost the signed principal.")
        after = io_action(origin, "task", cookie=cookie, query=ticket)["task"]
        expect(all(after.get(key) == before.get(key) for key in task_keys),
               "The PostgreSQL upgrade changed the existing ticket.")
        history = io_action(origin, "task-activity", cookie=cookie, query=ticket)["items"]
        expect([tuple(event.get(key) for key in event_keys) for event in history]
               == [tuple(event.get(key) for key in event_keys) for event in older_history],
               "The PostgreSQL upgrade changed the existing Activity.")
        verify_queue(origin, cookie)
        run("node", ROOT / "tools/release/compatibility_browser.mjs", playwright, origin, html, LEGACY_TASK,
            manifest, *([browser] if browser else []),
            env={**os.environ, "TASKBOARD_COMPAT_BROWSER_COOKIE": cookie}, timeout=40)
        verify_cli(sys.executable, predecessor, environment, origin, cookie, actor)
        detail = read_json(origin, MOUNT + "/api/v1/tasks/2", cookie=cookie)["task"]
        expect((detail["state"], detail["dri"]) == ("done", actor),
               "The mounted browser API did not read the retained CLI's completion.")
    print("Signed predecessor browser and CLI passed across a PostgreSQL server upgrade.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predecessor", type=Path, required=True)
    parser.add_argument("--mcp-python", type=Path, required=True)
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    database = os.environ["TASKBOARD_TEST_POSTGRES_DSN"]
    playwright = ROOT / "web/node_modules/playwright/index.mjs"
    os.environ["TASKBOARD_CI_PLAYWRIGHT"] = str(playwright)
    if args.browser:
        os.environ["TASKBOARD_CI_BROWSER"] = str(args.browser)
    names = (
        "test_members_are_required_by_all_ledger_apis_and_bind_by_subject",
        "test_expiry_logout_restart_and_startup_scope",
        "test_mounted_browser",
    )
    suite = unittest.TestSuite(PostgresOIDC(name) for name in names)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PostgresRecovery))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped:
        return 1

    run(sys.executable, "-B", "-W", "error::ResourceWarning", ROOT / "tools/test_python.py",
        "--require-no-skips", "test_tasks_attachments.PostgresAttachmentTest",
        env={**os.environ, "TASKBOARD_ATTACHMENTS_TEST_DSN": database})

    with ExitStack() as stack:
        scratch = Path(stack.enter_context(TemporaryDirectory(prefix="taskboard-postgres-deployment-")))
        dsn = disposable_schema(database, stack.callback)
        previous_clients(args.predecessor.resolve(), dsn, scratch, playwright, args.browser)
        mcp_dsn = disposable_schema(database, stack.callback)
        run(args.mcp_python.absolute(), "-I", ROOT / "tools/test_mcp_stdio.py",
            "TaskboardStdioTest.test_postgres_signed_workflow",
            env={**os.environ, "TASKBOARD_MCP_TEST_POSTGRES_DSN": mcp_dsn,
                 "TASKBOARD_MCP_FIXTURE_PYTHON": sys.executable}, timeout=150)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
