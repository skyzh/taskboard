"""Replay documented PostgreSQL deployment modes with signed disposable clients."""

import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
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
from tasks_service import create_app, set_oidc_member_on
from tasks_storage import Postgres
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
        with make_server("127.0.0.1", 0, lambda env, start: [], ssl_context=certificate(self.root),
                         request_handler=oidc.Quiet) as server:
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
