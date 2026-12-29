"""Replay a lost legacy create across an explicit upgrade of a disposable board."""

from contextlib import closing
import os
from pathlib import Path
from shlex import quote
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit

import compatibility_fixture as fixture
from compatibility_fixture import expect


def offline(operation, database, origin):
    # Run in the candidate checkout, isolated from the caller's package imports.
    sys.path.insert(0, os.getcwd())
    from tools.checkout import add_packages, add_tests

    add_packages("client", "cli", "server")
    add_tests()
    from test_tasks_service import FixtureRaft, SERVER
    from tasks_service import create_app
    import tasks_ring1
    import tasks_storage
    from taskboard_server.migrate import application_head

    dsn = os.environ.get("TASKBOARD_COMPAT_POSTGRES_DSN") or None
    with closing(tasks_storage.Postgres(dsn) if dsn else tasks_storage.open_sqlite(Path(database))) as db:
        with tasks_storage.write(db):
            expect(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == (1 if operation == "upgrade" else 4),
                   "Unexpected number of creations after retry.")
            if operation == "revoke":
                tasks_ring1.mark_private(db, "T", [])
                return
            revision = db.execute(f"SELECT version_num FROM {tasks_storage.SCHEMA_REVISION_TABLE}").fetchone()[0]
            expect(db.execute("SELECT COUNT(*) FROM ticket_create_receipts").fetchone()[0] == 1,
                   "The predecessor did not commit one receipt.")
    report = create_app(
        None if dsn else Path(database), postgres_dsn=dsn, schema_operation="upgrade", app_from=revision,
        public_url=origin + fixture.MOUNT, portal_reader=True, initial_project=("T", "Taskboard"),
        portal_upstream_token=fixture.PORTAL["X-Portal-Upstream-Token"],
        raft_config={
            "api_origin": "https://fixture-raft.invalid", "server_id": SERVER,
            "client_id": fixture.SERVICE, "client_secret": "synthetic-fixture-only", "transport": FixtureRaft(),
        },
    )
    expect(report["applied_revision"] == application_head(), "Explicit upgrade missed the candidate revision.")


def refused(origin, path, cookie, data, status):
    try:
        fixture.read_json(origin, path, cookie=cookie, data=data)
    except HTTPError as error:
        with error:
            expect(error.code == status, f"Expected {status} on {path}, got {error.code}.")
    else:
        raise fixture.CompatibilityFailure(f"Unexpected create success on {path}.")


def verify_legacy_create(python, predecessor, candidate, root, tls, *, postgres_dsn=None):
    database = root / "ledger.sqlite3"
    fields = dict(title="Legacy creation", step="Check once.", project="T")
    keyed = dict(fields, request_key="repeat-1")
    add = ("add", fields["title"], "--step", fields["step"], "--project", fields["project"])
    args = (*add, "--request-key", keyed["request_key"])
    paths = ("/tasks/api/v1/tasks", "/tasks/api/v1/raft/create-task")

    port = 0

    def server(source, stage):
        return fixture.fixture_server(python, source, root / stage, *tls, database=database, postgres_dsn=postgres_dsn, port=port)

    def prepare(operation, origin):
        subprocess.run([python, "-B", Path(__file__).resolve(), operation, database, origin], cwd=candidate,
                       env={**os.environ, "PYTHONPATH": "", "TASKBOARD_COMPAT_POSTGRES_DSN": postgres_dsn or ""},
                       timeout=45, check=True)

    with server(predecessor, "before") as (origin, cookie, _, env):
        port = urlsplit(origin).port  # PostgreSQL binds the public URL across restarts.
        # Only discard a successful response from the fixture's create action.
        shim = root / "before" / "raft"
        transport = shim.rename(shim.with_name("transport"))
        shim.write_text(f"""#!/bin/sh
case " $* " in
  *" --action create-task "*) {quote(str(transport))} "$@" >/dev/null && touch {quote(str(root / 'lost'))}
    exit 1 ;;
  *) exec {quote(str(transport))} "$@" ;;
esac
""")
        shim.chmod(0o700)
        sent = fixture.cli(python, predecessor, dict(env, XDG_STATE_HOME=str(root / "state")), *args)
        expect(sent.returncode != 0 and (root / "lost").exists(), "Did not lose a committed CLI reply.")
        original = fixture.io_action(origin, "create-task", cookie=cookie, data=keyed)
        expect(original["key"] == "T-1", "Predecessor replay created a different ticket.")
    prepare("upgrade", origin)
    with server(candidate, "after") as (origin, cookie, _, env):
        env["XDG_STATE_HOME"] = str(root / "state")
        for client in (predecessor, candidate):
            expect("T-1" in fixture.cli_success(python, client, env, *args), "CLI replay changed the ticket.")
        for path in paths:
            replay = fixture.read_json(origin, path, cookie=cookie, data=keyed)
            expect((replay["key"], replay["receipt"]) == ("T-1", original["receipt"]), "Receipt changed.")
            refused(origin, path, cookie, dict(keyed, title="Different"), 409)
        for key in ("T-2", "T-3"):
            expect(fixture.read_json(origin, paths[0], cookie=cookie, data=fields)["key"] == key,
                   "Separate unkeyed requests must remain distinct.")
        for _ in range(2):
            expect("T-4" in fixture.cli_success(python, candidate, env, *add, "--action-id", "local"),
                   "Local action repeated a creation.")
    prepare("revoke", origin)
    with server(candidate, "restricted") as (origin, cookie, _, env):
        for path in paths:
            refused(origin, path, cookie, keyed, 404)
        expect(fixture.cli(python, predecessor, env, *args).returncode != 0, "Revoked CLI replay succeeded.")


if __name__ == "__main__":
    offline(*sys.argv[1:])
