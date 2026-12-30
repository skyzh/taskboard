"""One closed-gate SQLite read in a fresh isolated operator subprocess."""

from contextlib import closing
from pathlib import Path
import sys
from urllib.parse import urlsplit

from release_plan import ReleaseRejected, verify_manifest


def probe(directory, binding, closed, *, candidate, public_url, portal_token, api_origin,
          server_id, client_id, client_secret, subject, project, issue_code):
    """Call only under WriterFence exclusion. Never reuse an interpreter across releases."""
    directory = Path(directory)
    database = Path(binding["database"])
    if (closed is not True or directory.resolve(strict=True) != directory
            or directory.name != candidate or database.resolve(strict=True) != database
            or not subject or not server_id or not project):
        raise ReleaseRejected("Missing or mismatched closed probe binding.")
    files = verify_manifest(directory, candidate)
    server = Path("packages/server/src")
    client = Path("packages/client/src")
    if not {server / "tasks_service.py", server / "raft_auth.py",
            server / "tasks_storage.py", server / "taskboard_server/migrate.py"} <= set(files):
        raise ReleaseRejected("Missing staged server sources.")
    sys.path[:0] = [str(directory / root) for root in (client, server)]
    import raft_auth
    import tasks_profiles
    import tasks_service
    import tasks_storage
    from taskboard_server import migrate, scheduled_work

    for module in (raft_auth, tasks_profiles, tasks_service, tasks_storage, migrate, scheduled_work):
        source = Path(module.__file__).resolve()
        if not source.is_relative_to(directory / server) or source.relative_to(directory) not in files:
            raise ReleaseRejected("Loaded a different server.")
    if binding["schema"] != migrate.application_head():
        raise ReleaseRejected("Wrong staged schema.")

    def check_database():
        info = database.stat()
        if [info.st_dev, info.st_ino] != binding["ledger"]:
            raise ReleaseRejected("Wrong staged ledger.")

    class Reader:
        def acquire(self):
            check_database()
            return tasks_storage.open_sqlite(database, write_existing=False)

    expected_key = None

    def verified_agent():
        nonlocal expected_key
        identity = auth.identity()
        if identity is None or (identity.server_id, identity.kind, identity.subject) != (server_id, "agent", subject):
            return None
        with closing(Reader().acquire()) as db:
            actor = tasks_profiles.for_identity(db, identity)
            if actor is None:
                return None
            expected_key = actor["ledger_key"]
        return identity

    check_database()
    with scheduled_work.ownership(database, "process"):
        with closing(Reader().acquire()) as db:
            if [row[0] for row in db.execute("SELECT version_num FROM taskboard_schema_revision")] != [binding["schema"]]:
                raise ReleaseRejected("Wrong ledger schema.")
        app = tasks_service.create_app(
            database, public_url=public_url, portal_upstream_token=portal_token,
            schema_startup="validate-only", sqlite_runtime=Reader(),
            raft_config=dict(server_id=server_id, client_id=client_id), identity_provider=verified_agent,
        )
        # Use normal agent OAuth and live userinfo. Keep sessions in memory and
        # omit the serving callback that refreshes profiles on successful login.
        auth = raft_auth.RaftAuth(app, public_origin=public_url.rstrip("/"), api_origin=api_origin,
                                  server_id=server_id, client_id=client_id, client_secret=client_secret)
        url = urlsplit(public_url)
        prefix = url.path.rstrip("/")
        options = dict(base_url=f"{url.scheme}://{url.netloc}", headers={"X-Portal-Upstream-Token": portal_token})
        browser = app.test_client()
        login = browser.get(prefix + "/auth/callback", query_string={"code": issue_code()}, **options)
        if login.status_code != 200:
            raise ReleaseRejected("Staged agent sign-in failed.")
        response = browser.get(prefix + "/api/v1/settings/permissions", query_string={"project": project}, **options)
        result = response.get_json() if response.status_code == 200 else {}
        if (not expected_key or result.get("project") != project
                or not any(item["id"] == expected_key for item in result["items"])):
            raise ReleaseRejected("Staged signed read failed.")
        check_database()
        return True
