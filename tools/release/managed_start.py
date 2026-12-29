"""Private managed entry point. Keep the original argv for master re-exec."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from release_storage import admitted_schema
from release_plan import ReleaseRejected, file_hash, verify_manifest
from writer_fence import Admission, digest


def require_generation(settings, literal):
    if not re.fullmatch("[0-9a-f]{64}", literal or "") or settings.get("writer_generation") != literal:
        raise ReleaseRejected("Pin the reviewed writer generation in the queued command and slot settings.")


MODE = "TASKS_REQUIRE_CURRENT_SCHEMA"
ROUTES = ("old-units", "queued-starts", "manager-retries", "boot-restore",
          "replacement", "manual-and-direct", "old-handles")


def require_mode():
    if os.environ.get(MODE) != "1":
        raise ReleaseRejected("Require effective validation-only mode before managed startup.")


def excluded(database, generation, route):
    # Offline integration boundary. No host verifier or config assertion is trusted.
    return None


def require_enrollment(release, generation):
    if generation is None and (release / "tools/migrate_database.py").is_file():
        raise ReleaseRejected("Do not launch an upgrade-capable release through a legacy command.")


def preflight(database, generation):
    require_mode()
    for route in ROUTES:
        if excluded(database, generation, route) is not True:
            raise ReleaseRejected("Old launch paths have not been excluded.")


def identity(info):
    return [info.st_dev, info.st_ino]


@contextmanager
def admitted(database, generation, role, release, scope=None):
    gate = Admission(SimpleNamespace(database=database))
    binding = gate.read().get("open")
    if not isinstance(binding, dict) or not binding.get("epoch") or digest(binding) != generation:
        raise ReleaseRejected("Closed or stale writer generation.")
    with gate.writer(binding) as lease:
        def validate(fd):
            require_mode()
            if (binding["launcher"] != file_hash(Path(__file__).resolve())
                    or identity(os.fstat(fd)) != binding["lease"] or identity(gate.lock.stat()) != binding["lease"]
                    or str(database.resolve(strict=True)) != binding["database"]
                    or identity(database.stat()) != binding["ledger"]
                    or str(release.resolve(strict=True)) != binding["roles"].get(role)
                    or gate.hold.exists() or gate.read() != {"open": binding}):
                raise ReleaseRejected("Managed writer identity or admission changed.")
            if "job_plan" in binding:
                if role == "sender":
                    raise ReleaseRejected("Only the enrolled SQLite owner may run jobs.")
                owner_plan(binding, database)
            elif role == "sender":
                if (file_hash(scope) != binding["scope"]
                        or Path(json.loads(scope.read_bytes())["ledger"]).resolve(strict=True) != database):
                    raise ReleaseRejected("Sender scope changed.")

        validate(lease.fileno())
        files = verify_manifest(release, release.name)
        entry = "tasks_managed_ready.py" if role == "sender" else "tasks"
        if Path(entry) not in files or Path("tools/migrate_database.py") not in files:
            raise ReleaseRejected("Require a reviewed managed release with schema validation.")
        validate(lease.fileno())
        if admitted_schema(database) != (binding["ledger"], binding["schema"]):
            raise ReleaseRejected("Managed ledger revision changed.")
        yield lease, validate


def owner_plan(binding, database):
    plan = Path(binding["job_plan"])
    if not plan.is_absolute() or file_hash(plan) != binding["job_plan_hash"]:
        raise ReleaseRejected("SQLite job plan changed.")
    data = json.loads(plan.read_bytes())
    scope = Path(data["scope_config"])
    if (data["ledger"] != str(database) or data["default"] != "server"
            or not {"delivery", "schedule"} <= data["jobs"].keys()
            or set(data["jobs"].values()) - {"default", "server"}
            or file_hash(scope) != binding["scope"]):
        raise ReleaseRejected("Require a single server with the enrolled schedule and delivery jobs.")
    return str(plan)


def command(database, generation, role):
    return [str(Path(__file__).resolve()), str(database), generation, role]


def start(database, generation, role, entry, *args):
    require_mode()
    database, entry = Path(database), Path(entry)
    if role == "sender":
        if entry.name != "tasks_managed_ready.py" or args[:2] != ("run-service", "--config"):
            raise ReleaseRejected("Unexpected sender command.")
        scope = Path(args[2])
    else:
        if (entry.name != "tasks" or args != ("--db", str(database), "serve", "--portal-reader",
                "--websocket-revisions", "--host", "127.0.0.1", "--port", role)):
            raise ReleaseRejected("Unexpected slot command.")
        scope = None
    release = entry.parent
    with admitted(database, generation, role, release, scope) as (lease, validate):
        # The kernel releases this duplicate on exit, after Python teardown, even
        # when main raises or returns while worker threads still hold handles.
        binding = Admission(SimpleNamespace(database=database)).read()["open"]
        if "job_plan" in binding:
            os.environ["TASKS_JOB_PLAN"] = owner_plan(binding, database)
        lifetime = os.dup(lease.fileno())

        def replacement():
            try:
                validate(lifetime)
            except BaseException:
                os._exit(3)  # register_at_fork otherwise ignores callback errors

        os.register_at_fork(after_in_child=replacement)
        sys.path.insert(0, str(release))
        from tools.checkout import add_packages
        if role == "sender":
            add_packages("client", "server")
            from taskboard_server.managed_ready_operator import main
        else:
            add_packages("client", "cli", "server")
            from taskboard_cli import main
        validate(lifetime)
        return main(list(args))


if __name__ == "__main__":
    raise SystemExit(start(*sys.argv[1:]))
