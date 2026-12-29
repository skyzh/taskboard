"""Stop a populated previous board and upgrade it before serving any candidate traffic."""

from contextlib import ExitStack
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlsplit

from compatibility_fixture import MANIFEST, actions, expect, fixture_server, io_action, read_json, seed, verify_queue
from release_compatibility import certificate


def observed(origin, cookie):
    def read(name):
        return io_action(origin, name, cookie=cookie, query={"id": "T-2"})

    task = read("task")["task"]
    events = read("task-activity")["items"]
    expect(events and task["key"] == "T-2", "Missing upgrade fixture.")
    return (
        io_action(origin, "context", cookie=cookie)["actor"]["id"],
        [task[k] for k in ("id", "key", "title", "dri", "state", "note")],
        [[event.get(k) for k in ("id", "action", "actor", "note", "details")] for event in events],
    )


def verify_upgrade(previous, candidate, root, tls, dsn):
    with fixture_server(sys.executable, previous, root / "before", *tls, postgres_dsn=dsn) as mounted:
        origin, cookie, database, _ = mounted
        seed(sys.executable, previous, origin, cookie, database, postgres_dsn=dsn)
        before = observed(origin, cookie)
        keyed = "request_key" in actions(read_json(origin, MANIFEST))["create-task"]["parameters"]

    with fixture_server(sys.executable, candidate, root / "after", *tls, postgres_dsn=dsn,
                        database=database, port=urlsplit(origin).port, upgrade=True) as mounted:
        origin, cookie = mounted[:2]
        expect(observed(origin, cookie) == before, "Upgrade changed the principal, ticket or history.")
        try:
            io_action(origin, "create-task", cookie=None, data={"title": "Denied", "step": "Test.", "project": "T"})
        except HTTPError as error:
            with error:
                expect(error.code in (401, 403), "Unexpected signed-out creation response.")
        else:
            raise ValueError("Signed-out write allowed after upgrade.")
        verify_queue(origin, cookie)
    return keyed


def verify_engines(previous, candidate, state, postgres):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/integration"))
    from postgres_fixture import disposable_schema

    for engine in ("SQLite", "PostgreSQL"):
        print(f"Checking {engine} upgrade from {previous.name}", flush=True)
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory(dir=state)))
            tls = certificate(root)

            def schema():
                return disposable_schema(postgres, stack.callback) if engine == "PostgreSQL" else None

            if verify_upgrade(previous, candidate, root, tls, schema()):
                from legacy_create_pair import verify_legacy_create

                retry = root / "retry"
                retry.mkdir()
                verify_legacy_create(sys.executable, previous, candidate, retry, tls, postgres_dsn=schema())
